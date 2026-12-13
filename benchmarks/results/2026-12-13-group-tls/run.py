"""Compare two uninstrumented Linux servers with the archived mixed TLS client."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from types import SimpleNamespace
import time

if not Path(__file__).with_name("gather_mixed.py").is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "2026-12-13-tls-gather/mixed"))
import gather_mixed as mix

ARMS = ("base", "buffer")
CAP = 64 << 20


def schedule(smoke=False):
    for pair in range(1 if smoke else 8):
        for size in ((65536, 64) if pair % 4 < 2 else (64, 65536)):
            for arm in (ARMS if pair % 2 == 0 else ARMS[::-1]):
                yield pair, size, arm, 160 if smoke else (1600 if size == 65536 else 4000)


def serve(binary, lab, token, spec, phase):
    docker = mix.docker
    cid = docker("run", "-d", "--pull=never", "--network=none", "--cpus=2",
                 "--memory=64m", "--memory-swap=64m", "--user", f"{os.getuid()}:{os.getgid()}",
                 "-e", "MALLOC_ARENA_MAX=2", "-v", f"{binary}:/server:ro",
                 "-v", f"{lab}:{lab}", mix.DEB, "/server", str(lab / "config"))
    try:
        until = time.monotonic() + 30
        while True:
            log = docker("logs", cid, stderr=subprocess.STDOUT)
            ready = [s for s in log.splitlines() if s.startswith("READY ")]
            if ready:
                break
            if time.monotonic() > until or docker("inspect", "-f", "{{.State.Running}}", cid) != "true":
                raise RuntimeError(log)
            time.sleep(.05)
        folder = mix.cgroup(cid)
        pid = int((folder / "cgroup.procs").read_text())
        if (folder / "memory.max").read_text().strip() != str(CAP) or int((folder / "memory.swap.max").read_text()):
            raise RuntimeError("unexpected cgroup memory settings")
        params = dict(spec, phase=phase, port=int(ready[0].split()[1].rsplit(":", 1)[1]),
                      sdk="/sdk", cgroup=mix.MOUNT, ca=str(lab / "cert"))
        mounts = [a for name in mix.CGROUP_FILES for a in
                  ("--mount", f"type=bind,source={folder / name},target={mix.MOUNT}/{name},readonly")]
        client = docker("run", "--rm", "--pull=never", f"--network=container:{cid}", "--cpus=2",
                        "-e", "BENCH_TOKEN", "-v", f"{Path(mix.__file__).resolve()}:/ab.py:ro",
                        "-v", f"{Path('buffer/sdk/python').resolve()}:/sdk:ro",
                        "-v", f"{lab / 'cert'}:{lab / 'cert'}:ro", *mounts, mix.PY,
                        "python", "-B", "/ab.py", "client", json.dumps(params),
                        env=dict(os.environ, BENCH_TOKEN=token), timeout=240)
        usage = mix.cgroup_snapshot(folder)
        status = Path(f"/proc/{pid}/status").read_text().splitlines()
        hwm = next(int(line.split()[1]) for line in status if line.startswith("VmHWM:"))
        docker("stop", "-t", "30", cid)
        exit_state = docker("inspect", "-f", "{{.State.ExitCode}} {{.State.OOMKilled}}", cid)
        log = docker("logs", cid, stderr=subprocess.STDOUT)
        stats = [json.loads(s.split(" ", 1)[1]) for s in log.splitlines() if s.startswith("ECONOMY_STATS ")]
        if exit_state != "0 false" or len(stats) != 1:
            raise RuntimeError((exit_state, log))
        return json.loads(client), dict(stats=stats[0], peak=usage["memory.peak"],
                                       events=usage["memory.events"], rss_kib=hwm)
    finally:
        docker("rm", "-f", cid)


def trial(pair, size, arm, ops):
    binary = Path(arm + "-server").resolve(strict=True)
    spec = dict(ops=mix.lane_ops(ops, 4, "steady"), pool=32, value_bytes=size,
                pattern="steady", burst=20, gap_ms=20, seed=pair + 1)
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
        lab, token = Path(folder), secrets.token_hex(32)
        mix.setup(SimpleNamespace(log_mib=128), lab, "economy", token)
        config = json.loads((lab / "config").read_text())
        config["projects"][0]["idle_timeout_ms"] = 60000
        (lab / "config").write_text(json.dumps(config))
        phases = {}
        for phase in ("seed", "load", "restart"):
            result, metrics = serve(binary, lab, token, spec, phase)
            phases[phase] = dict(result=result, **metrics)
    return dict(pair=pair, size=size, arm=arm, ops=ops, spec=spec, phases=phases,
                binary=hashlib.sha256(binary.read_bytes()).hexdigest())


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--smoke"]):
        raise SystemExit("usage: run.py [--smoke]")
    from review import check
    for args in schedule("--smoke" in sys.argv):
        row = trial(*args)
        check(row, args)
        print(json.dumps(row, separators=(",", ":")), flush=True)
