"""Interrupt only a fresh, private TLS worker over SSH and check its state from another host."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import shlex
import socket
import subprocess
import sys
import tempfile
import time

import upgrade_drill as drill

SSH = ["ssh", "-oBatchMode=yes", "-oConnectTimeout=10", "-oServerAliveInterval=10",
       "-oServerAliveCountMax=3"]

PROFILES = ("ordinary", "economy")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def control_line(stream, limit, timeout):
    # This Unix-only command runs its controller and supervisor on their main threads.
    def expired(*_):
        raise TimeoutError("control message timed out")
    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        line = stream.readline(limit)
        require(line.endswith("\n"), "incomplete control message")
        return line
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def check_active(client, log):
    data = log.read_bytes()
    require(client.poll() is None and b"\nunknown " not in data and b"\nrefused " not in data,
            "observer already stopped before interrupt")


def check_terminal(log, report, *, atomic=False):
    import durability_observer as observer
    require(report.get("record_reason") == "transport", "expected transport interruption")
    run = observer.Run(report["project"], report["profile"], report["run_id"], 128, atomic=atomic)
    data = log.read_bytes()
    require(data.endswith(run.event("unknown", report["acknowledged"])),
            "missing or incomplete terminal outcome")
    return hashlib.sha256(data).hexdigest()


@contextmanager
def control_process(command):
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as conn:
        try:
            yield conn
        finally:
            if conn.poll() is None:
                conn.kill()


def serve(binary, profile, expected):
    """Private control pipe. Never accept an existing project, store, PID or config."""
    binary = Path(binary).resolve(strict=True)
    require(hashlib.sha256(binary.read_bytes()).hexdigest() == expected, "binary mismatch")
    token = control_line(sys.stdin, 66, 30).strip()
    require(re.fullmatch("[0-9a-f]{64}", token), "missing test credential")
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        root = Path(tmp).resolve()
        cert, key = drill.generate_self_signed_tls(root / "tls", [])
        spec = drill.build_project_spec("durability-test-" + profile, token,
                                        economy_bytes=16 << 20 if profile == "economy" else None)
        config = drill.write_server_config(root / "config", data_root=drill.make_private_dir(root / "data"),
                                           tls_cert=cert, tls_key=key, projects=[spec])
        for action in ("interrupt", "done"):
            with subprocess.Popen([binary, config], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, stdin=subprocess.DEVNULL) as worker:
                try:
                    port = drill.wait_ready_port(worker)
                    print(json.dumps([port, cert.read_text()]), flush=True)
                    require(control_line(sys.stdin, 16, 240).strip() == action, "controller disconnected")
                    if action == "interrupt":
                        worker.kill()
                        require(worker.wait(timeout=10) == -9, "did not observe SIGKILL")
                    else:
                        worker.terminate()
                        require(worker.wait(timeout=10) == 0, "unclean exit")
                finally:
                    if worker.poll() is None:
                        worker.kill()


@contextmanager
def tunnel(host, target):
    require(type(target) is int and 0 < target < 65536, "invalid remote port")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    forward = f"127.0.0.1:{port}:127.0.0.1:{target}"
    with subprocess.Popen([*SSH, "-oExitOnForwardFailure=yes",
                           "-N", "-L", forward, host], stdin=subprocess.DEVNULL) as child:
        try:
            for _ in range(200):
                require(child.poll() is None, "SSH forwarding failed")
                try:
                    with socket.create_connection(("127.0.0.1", port), .25):
                        break
                except OSError:
                    time.sleep(.05)
            else:
                raise TimeoutError("no local listener")
            yield port
        finally:
            child.kill()


def send(conn, value):
    conn.stdin.write(value + "\n")
    conn.stdin.flush()


def trial(args, profile, trigger, out):
    folder = out / f"{profile}-{trigger}"
    folder.mkdir(mode=0o700)
    cert, log = folder / "ca.pem", folder / "oracle"
    token = secrets.token_hex(32)
    command = shlex.join(["python3", "-B", "scripts/observer_process_drill.py",
                          "serve", args.binary, args.sha256, profile])
    with control_process([*SSH, "-T", "-oClearAllForwardings=yes", args.host,
                          f"cd {shlex.quote(args.remote_root)} && {command}"]) as conn:
        send(conn, token)
        for phase in ("record", "verify"):
            remote, pem = json.loads(control_line(conn.stdout, 16384, 45))
            if phase == "record":
                cert.write_text(pem)
            else:
                require(cert.read_text() == pem, "server certificate changed")
            with tunnel(args.host, remote) as port:
                cmd = [sys.executable, "-B", str(Path(__file__).with_name("durability_observer.py")),
                       phase, "--project", "durability-test-" + profile, "--profile", profile,
                       "--disposable-target", "--host", "127.0.0.1", "--port", str(port),
                       "--server-name", "localhost", "--credential", "operator",
                       "--ca-file", str(cert), "--oracle", str(log)]
                if phase == "record":
                    cmd.extend(["--groups", "128"])
                    if args.atomic:
                        cmd.append("--atomic")
                else:
                    cmd.extend(["--journal-sha256", journal_digest])
                with subprocess.Popen(cmd, env=dict(os.environ, EMDA_OBSERVER_TOKEN=token),
                                      stdout=subprocess.PIPE, text=True) as client:
                    try:
                        if phase == "record":
                            until = time.monotonic() + 120
                            while not log.exists() or log.read_bytes().count(b"\nack ") < trigger:
                                require(client.poll() is None and time.monotonic() < until,
                                        "observer did not reach trigger")
                                time.sleep(.005)
                            check_active(client, log)
                            send(conn, "interrupt")
                        output = client.communicate(timeout=180)[0]
                        require(client.returncode == (1 if phase == "record" else 0) and output,
                                "unexpected observer exit")
                    finally:
                        if client.poll() is None:
                            client.kill()
                result = json.loads(output)
                require(trigger <= result["acknowledged"] < 384 and result["stop"] == "unknown",
                        "did not interrupt a pending run")
                if args.atomic:
                    require(result.get("atomic_batches_acknowledged") == (result["acknowledged"] + 1) // 3,
                            "wrong atomic batch count")
                if phase == "record":
                    initial = result
                    journal_digest = check_terminal(log, initial, atomic=args.atomic)
                    require(initial["journal_sha256"] == journal_digest, "record digest mismatch")
                else:
                    require(result["journal_sha256"] == check_terminal(log, initial, atomic=args.atomic) == journal_digest,
                            "journal digest changed")
                    require(all(initial[k] == result[k] for k in ("acknowledged", "run_id", "stop")),
                            "journal changed")
        send(conn, "done")
        require(conn.wait(timeout=15) == 0, "remote supervisor failed")
    return dict(result, binary=args.sha256, trigger=trigger, signal=9,
                journal_sha256=journal_digest, record_reason=initial["record_reason"])


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for action in ("run", "serve"):
        sub = modes.add_parser(action)
        sub.add_argument("binary")
        sub.add_argument("sha256")
        if action == "serve":
            sub.add_argument("profile", choices=PROFILES)
        else:
            sub.add_argument("--atomic", action="store_true")
            sub.add_argument("host")
            sub.add_argument("remote_root")
            sub.add_argument("output", type=Path)
    args = parser.parse_args()
    require(re.fullmatch("[0-9a-f]{64}", args.sha256), "invalid binary digest")
    if args.mode == "serve":
        serve(args.binary, args.profile, args.sha256)
        return
    require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]*", args.host), "expected an SSH alias")
    require(args.remote_root.startswith("/"), "use an absolute remote directory")
    args.output.mkdir(mode=0o700)
    for profile in PROFILES:
        for trigger in (8, 37, 96):
            print(json.dumps(trial(args, profile, trigger, args.output)), flush=True)


if __name__ == "__main__":
    main()
