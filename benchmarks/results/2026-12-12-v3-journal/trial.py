"""Compare only fresh disposable V3 logs. Never pass an existing data directory."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def drive(phase):
    from emda_db import Client, ConnectError
    client = Client(host="127.0.0.1", port=7443, server_name="localhost",
                    project="kvbench-disposable-test", credential="owner",
                    token=os.environ["BENCH_TOKEN"], ca_file="/ca", timeout=15)
    deadline = time.monotonic() + 15
    while True:
        try:
            client.project_status()
            break
        except ConnectError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.05)
    if phase == "init":
        client.kv_put("seed", b"ok")
        return {}
    report = {}
    for size in (64, 4096):
        with client.open_session() as c:
            if c.kv_get("seed") != b"ok":
                raise RuntimeError("missing seed")
            ops = [(f"k{size}-{i}", i.to_bytes(4, "big") * (size // 4)) for i in range(768)]
            times = []
            for k, value in ops:
                if phase == "verify":
                    if c.kv_get(k) != value:
                        raise RuntimeError("value mismatch")
                else:
                    start = time.monotonic_ns()
                    c.kv_put(k, value)
                    times.append(time.monotonic_ns() - start)
            if times:
                times.sort()
                report[size] = dict(acks=len(times), ops_s=1e9 * len(times) / sum(times),
                                    p50_us=times[383] / 1000, p99_us=times[760] / 1000,
                                    max_us=times[-1] / 1000)
            else:
                report[size] = dict(verified=len(ops))
    return report


def trial(lab, root, binary, profile, journal):
    server, token = lab.setup_emda(root, profile, binary, runtime="python")
    cap = 64 if profile == "economy" else 512
    out = dict(profile=profile, journal=journal, memory_mib=cap)
    for phase in ("init", "write", "verify"):
        if phase != "init":
            path = root / "projects/kvbench-disposable-test/data/records.log"
            with path.open("rb") as f:
                if f.read(8) != b"EMDALOG3":
                    raise RuntimeError("not V3")
            if phase == "write" and journal:
                subprocess.run(["chattr", "+j", str(path)], check=True)
            attrs = subprocess.check_output(["lsattr", str(path)], text=True).split()[0]
            if ("j" in attrs) != journal:
                raise RuntimeError("wrong inode mode")
            out["flags"] = attrs
        cid = lab.docker("run", "-d", "--network=none", "--cpus=2",
                         f"--memory={cap}m", f"--memory-swap={cap}m", *server)
        try:
            out[phase] = json.loads(lab.docker(
                "run", "--rm", "--network", f"container:{cid}", "-e", "BENCH_TOKEN",
                "-v", f"{root}/cert:/ca:ro", "-v", f"{lab.ROOT}/sdk/python:/sdk:ro",
                "-v", f"{Path(__file__).resolve()}:/trial.py:ro", "-e", "PYTHONPATH=/sdk",
                lab.PY, "python", "-B", "/trial.py", "client", phase,
                env=dict(os.environ, BENCH_TOKEN=token)))
            sample = lab.sample(cid)
            lab.check_oom("worker", sample)
            if phase == "write":
                out["io"] = sample["io.stat"]
            lab.docker("stop", "-t", "30", cid)
            if lab.docker("wait", cid) != "0":
                raise RuntimeError("server exit")
        finally:
            lab.docker("rm", "-fv", cid)
    return out


if __name__ == "__main__":
    if sys.argv[1] == "client":
        print(json.dumps(drive(sys.argv[2])))
    else:
        from scripts.benchmarks.kv_competitors import docker_lab as lab
        for pair in range(1, 5):
            for profile in ("ordinary", "economy"):
                for journal in ([False, True] if pair % 2 else [True, False]):
                    with tempfile.TemporaryDirectory(dir=lab.ROOT) as directory:
                        report = trial(lab, Path(directory), Path(sys.argv[1]).resolve(), profile, journal)
                        print(json.dumps(dict(report, pair=pair)), flush=True)
