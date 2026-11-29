"""Prepare and verify a disposable packed publication power-loss fixture."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
import selectors
from pathlib import Path
import signal
import subprocess
import sys
import time

from fixture_power import ProbeClient, UPDATE, fixture, server

CHANGED = 1025
ROWS = 4096
DOMAIN = b"EMDA managed SQL projection v1"


@contextmanager
def stopping_server(binary, config, artifact, shim, phase):
    env = dict(os.environ, LD_PRELOAD=str(shim),
               EMDA_CRASH_TARGET=str(artifact), EMDA_CRASH_PHASE=phase)
    with subprocess.Popen([binary, config], stdout=subprocess.PIPE, env=env) as child:
        try:
            with selectors.DefaultSelector() as poll:
                poll.register(child.stdout, selectors.EVENT_READ)
                assert poll.select(15), "server never became ready"
                line = child.stdout.readline().decode().strip()
            assert line.startswith("READY 127.0.0.1:"), line
            yield int(line.rsplit(":", 1)[1]), child
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)


def wait_for_stop(child):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = os.waitid(os.P_PID, child.pid, os.WSTOPPED | os.WEXITED | os.WNOWAIT | os.WNOHANG)
        if state:
            assert (state.si_code, state.si_status) == (os.CLD_STOPPED, signal.SIGSTOP), state
            return
        time.sleep(0.002)
    raise AssertionError("rename hook never stopped the server")


def verify_values(reader, changed):
    for start in range(0, ROWS, 64):
        actual = reader.sql_read(
            "SELECT id,score FROM tickets WHERE id>=? AND id<? ORDER BY id", (start, start + 64)
        )["rows"]
        expected = [[row, 1 if row < changed else 0] for row in range(start, start + 64)]
        assert actual == expected, (start, actual[:4])


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def setup_sync(root, binary, config):
    """Sync only setup files and the fixture directory before arming."""
    for path in (binary, config, root / "reader.token", root / "projection.key",
                 root / "cert.pem", root / "key.pem"):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    for path in dict.fromkeys((root, *root.parents, *binary.parents)):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def authenticate(root, artifact):
    raw = artifact.read_bytes()
    assert len(raw) >= 84 and raw[:8] == b"EMDASPK1", "invalid projection envelope"
    key = (root / "projection.key").read_bytes()
    actual = hmac.digest(key, DOMAIN + hashlib.sha256(raw[:-32]).digest(), "sha256")
    assert hmac.compare_digest(raw[-32:], actual), "invalid projection HMAC"
    end = int.from_bytes(raw[8:16], "little")
    assert 0 < end <= (64 << 20), "invalid packed prefix length"
    with artifact.with_name("records.log").open("rb") as log:
        prefix = log.read(end)
    assert prefix.startswith(b"EMDALOG3"), "fixture used a different witness format"
    assert len(prefix) == end and hashlib.sha256(prefix).digest() == raw[16:48], "wrong log prefix"
    return sha(raw)


def arm(args):
    root = args.root.resolve()
    assert root.name.startswith("packed-power-"), root
    root.mkdir(mode=0o700)
    binary = args.binary.resolve()
    config, connect, artifact = fixture(binary, root)
    initial = authenticate(root, artifact)
    setup_sync(root, binary, config)
    with stopping_server(binary, config, artifact, args.shim, args.phase) as (port, child):
        writer = connect(port, "admin")
        reader = connect(port, "reader")
        for start in range(0, CHANGED, 64):
            upper = min(start + 64, CHANGED)
            assert writer.sql(UPDATE, (1, start, upper))["rows"] == upper - start
            if upper < CHANGED:
                assert reader.sql_read("SELECT SUM(score) FROM tickets")["rows"] == [[upper]]

        def request():
            try:
                assert reader.sql_read("SELECT SUM(score) FROM tickets")["rows"] == [[CHANGED]]
            except (EOFError, OSError):
                pass

        with ThreadPoolExecutor(max_workers=1) as executor:
            trigger = executor.submit(request)
            wait_for_stop(child)
            visible = authenticate(root, artifact)
            assert (visible == initial) == (args.phase == "before")
            receipt = dict(
                phase=args.phase, mode="simulated" if args.simulate else "physical",
                boot_id=boot_id(), root=str(root), acknowledged_updates=CHANGED,
                binary_sha256=sha(binary.read_bytes()), original_sha256=initial,
                visible_sha256=visible, pid=child.pid,
            )
            print(json.dumps(receipt), flush=True)
            try:
                if not args.simulate:
                    child.wait(timeout=120)
                    raise RuntimeError("fixture stopped without a power interruption")
            finally:
                if child.poll() is None:
                    child.kill()
                    assert child.wait(timeout=10) == -signal.SIGKILL
            trigger.result(timeout=10)


def verify(args):
    receipt = json.load(sys.stdin)
    same_boot = receipt["boot_id"] == boot_id()
    if receipt["mode"] == "physical" and same_boot:
        raise RuntimeError("physical verification requires a different boot ID")
    assert receipt["acknowledged_updates"] == CHANGED
    assert receipt["phase"] in ("before", "after")
    root = args.root.resolve(strict=True)
    assert str(root) == receipt["root"]
    binary = args.binary.resolve()
    assert sha(binary.read_bytes()) == receipt["binary_sha256"]
    config = root / "server.json"
    artifact = root / "projects" / "bench" / "sql" / "packed.scan"
    existing = authenticate(root, artifact) if artifact.exists() else None
    permitted = {receipt["original_sha256"]}
    if receipt["phase"] == "after":
        permitted.update((receipt["visible_sha256"], None))
    assert existing in permitted, "unexpected generation recovered"
    if existing == receipt["visible_sha256"] and receipt["phase"] == "after":
        recovered_generation = "replacement"
    elif existing is None:
        recovered_generation = "missing"
    else:
        recovered_generation = "original"
    token = (root / "reader.token").read_text()
    cert = root / "cert.pem"
    with server(binary, config) as (port, _):
        verify_values(ProbeClient(port, "reader", token, cert), CHANGED)
    if existing is None:
        subprocess.run([binary, "prepare-packed-sql", artifact.parent, "tickets",
                        root / "projection.key"], check=True, stdout=subprocess.DEVNULL)
    with server(binary, config) as (port, _):
        reader = ProbeClient(port, "reader", token, cert)
        verify_values(reader, CHANGED)
        deadline = time.monotonic() + 10
        while authenticate(root, artifact) == receipt["original_sha256"]:
            if time.monotonic() > deadline:
                raise RuntimeError("projection did not roll over after reopen")
            assert reader.sql_read("SELECT SUM(score) FROM tickets")["rows"] == [[CHANGED]]
            time.sleep(0.005)
        final = authenticate(root, artifact)
    cleanup = json.loads(subprocess.check_output(
        [args.cleanup, "attempt", artifact.parent, "cleanup"], text=True))
    assert cleanup["status"] == "success"
    assert authenticate(root, artifact) == final
    assert not list(artifact.parent.glob(".emda-stage-v1-*"))
    print(json.dumps(dict(mode=receipt["mode"], phase=receipt["phase"], new_boot=not same_boot,
                          initial_recovered_generation=recovered_generation,
                          acknowledged_updates=CHANGED, checked_row_values=8192,
                          final_sha256=final, cleanup=cleanup)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("arm")
    prepare.add_argument("binary", type=Path)
    prepare.add_argument("root", type=Path)
    prepare.add_argument("shim", type=Path)
    prepare.add_argument("phase", choices=("before", "after"))
    prepare.add_argument("--simulate", action="store_true")
    recover = commands.add_parser("verify")
    recover.add_argument("binary", type=Path)
    recover.add_argument("root", type=Path)
    recover.add_argument("cleanup", type=Path)
    args = parser.parse_args()
    (arm if args.command == "arm" else verify)(args)


if __name__ == "__main__":
    main()
