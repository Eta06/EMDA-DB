"""Linux economy atomic-write trial with separate server and driver cgroups."""
import argparse
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

LANES = 4
WIDTH = 16
CALLS = 800
POOL = 256


def require(ok, what):
    if not ok:
        raise RuntimeError(what)


def memory(path, mib):
    def number(name):
        return int((path / name).read_text())

    require(number("memory.max") == mib << 20 and number("memory.swap.max") == 0,
            "unexpected cgroup memory limits")
    events = {k: int(v) for k, v in (line.split() for line in
              (path / "memory.events").read_text().splitlines())}
    require(events["oom"] == events["oom_kill"] == 0, "OOM event")
    stats = dict(line.split() for line in (path / "memory.stat").read_text().splitlines())
    return dict(limit_mib=mib, peak=number("memory.peak"), current=number("memory.current"),
                anon=int(stats["anon"]), file=int(stats["file"]), events=events)


def batch(index, mode, pool):
    start = index * WIDTH
    # An overwrite always stays on the same lane. Every revision is distinct.
    return [(f"k{i if mode == 'insert' else i % POOL:07}",
             i.to_bytes(8, "big") + pool[i % POOL]) for i in range(start, start + WIDTH)]


def drive(mode, phase, port):
    import emda_db
    import ssl

    def connect():
        client = emda_db.Client(host="127.0.0.1", port=int(port), server_name="localhost",
                                project="economy", credential="operator",
                                token=Path("/client/token").read_text(),
                                ca_file="/client/cert.pem", timeout=10)
        session = client.open_session()
        tls = session._stream
        require(tls.version() == "TLSv1.3" and tls.group().upper() == "X25519MLKEM768"
                and tls.cipher()[0] == "TLS_AES_256_GCM_SHA384", "unexpected TLS")
        return session

    pool = [hashlib.shake_256(j.to_bytes(8, "big")).digest(4088) for j in range(POOL)]
    count = LANES * CALLS
    if phase == "verify":
        first = 0 if mode == "insert" else count - POOL // WIDTH
        with connect() as stream:
            require(stream.kv_get("warm") == b"warm", "warmup missing")
            for index in range(first, count):
                keys, values = zip(*batch(index, mode, pool))
                require(stream.kv_get_many(list(keys)) == list(values), f"mismatch {index}")
        result = dict(verified=(count - first) * WIDTH + 1)
    else:
        with connect() as stream:
            stream.kv_put("warm", b"warm")
        ctx = multiprocessing.get_context("fork")
        ready = ctx.Barrier(LANES + 1, timeout=30)
        go = ctx.Event()

        def writer(lane, pipe):
            with connect() as stream:
                ready.wait()
                require(go.wait(30), "no start")
                samples = []
                for i in range(lane, count, LANES):
                    entries = batch(i, mode, pool)
                    before = time.monotonic_ns()
                    stream.kv_put_many(entries)
                    samples.append(time.monotonic_ns() - before)
                pipe.send((time.monotonic_ns(), samples))

        workers = []
        for lane in range(LANES):
            receive, send = ctx.Pipe(duplex=False)
            child = ctx.Process(target=writer, args=(lane, send))
            child.start()
            send.close()
            workers.append((child, receive))
        ready.wait()
        start = time.monotonic_ns()
        go.set()
        reports = [pipe.recv() for _, pipe in workers]
        for child, pipe in workers:
            pipe.close()
            child.join(10)
            require(child.exitcode == 0, "writer failed")
        samples = sorted(n for _, lane in reports for n in lane)
        require(len(samples) == count and samples[0] > 0, "incomplete samples")
        elapsed = max(end for end, _ in reports) - start
        result = dict(calls=count, elapsed_ns=elapsed, keys_s=count * WIDTH * 1e9 / elapsed,
                      p50_ns=samples[(count - 1) // 2], p99_ns=samples[(99 * count - 1) // 100],
                      max_ns=samples[-1], over50=sum(n > 50_000_000 for n in samples),
                      lanes_ns=[lane for _, lane in reports])
    result.update(memory=memory(Path("/sys/fs/cgroup"), 128),
                  python=sys.version.split()[0], openssl=ssl.OPENSSL_VERSION)
    print(json.dumps(result))


def trial(binary, mode, replay, mib):
    from scripts import upgrade_drill as drill
    from scripts.benchmarks.kv_competitors.docker_lab import PY, ROOT, disk_scratch, docker, group_path

    with disk_scratch() as tmp:
        root = Path(tmp).resolve()
        data = drill.make_private_dir(root / "data")
        cert, key = drill.generate_self_signed_tls(root / "tls", [])
        client = drill.make_private_dir(root / "client")
        token = secrets.token_hex(32)
        (client / "token").write_text(token)
        (client / "cert.pem").write_bytes(cert.read_bytes())
        spec = drill.build_project_spec("economy", token, economy_bytes=1 << 30, data_log_bytes=1 << 30)
        spec["max_live_keys_per_store"] = LANES * WIDTH * CALLS + 64
        cfg = drill.write_server_config(root / "config.json", data_root=data, tls_cert=cert,
                                        tls_key=key, projects=[spec])
        reports = {}
        for phase in ("load", "verify"):
            cid = docker("run", "-d", "--pull=never", "--network=none", "--cpuset-cpus=2,3",
                         "--cpus=2", f"--memory={mib}m", f"--memory-swap={mib}m",
                         "-v", f"{root}:{root}", "-v", f"{binary}:/server:ro",
                         "-e", f"EMDA_PROBE_DELTA_REPLAY={replay}",
                         "-e", "EMDA_PROBE_DELTA_TIMELINE=1", PY, "/server", str(cfg))
            try:
                for _ in range(200):
                    lines = docker("logs", cid, stderr=subprocess.STDOUT).splitlines()
                    ready = [line for line in lines if line.startswith("READY 127.0.0.1:")]
                    if ready:
                        break
                    time.sleep(.05)
                require(len(ready) == 1, f"startup failed: {lines[-3:]}")
                port = ready[0].rsplit(":", 1)[1]
                group = group_path(cid)
                result = json.loads(docker(
                    "run", "--rm", "--pull=never", "--network", f"container:{cid}",
                    "--cpuset-cpus=4,5", "--cpus=2", "--memory=128m", "--memory-swap=128m",
                    "-v", f"{client}:/client:ro", "-v", f"{Path(__file__).resolve()}:/drive.py:ro",
                    "-v", f"{ROOT}/sdk/python:/sdk:ro", "-e", "PYTHONPATH=/sdk", PY,
                    "python", "-B", "/drive.py", "drive", mode, phase, port, timeout=150))
                result["server"] = memory(group, mib)
                result["server"]["cpu"] = (group / "cpu.stat").read_text()
                result["server"]["io"] = (group / "io.stat").read_text()
                docker("kill", "--signal", "KILL" if phase == "load" else "TERM", cid)
                result["exit"] = int(docker("wait", cid, timeout=20))
                require(result["exit"] == (137 if phase == "load" else 0), "unexpected exit")
                require(docker("inspect", "-f", "{{.State.OOMKilled}}", cid) == "false", "server OOM")
                result["replays"] = docker("logs", cid, stderr=subprocess.STDOUT).count("Ok(ReplayPublished)")
                reports[phase] = result
            finally:
                docker("rm", "-f", cid)
        return reports


def main():
    from scripts.benchmarks.kv_competitors.docker_lab import PY, ROOT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--mib", type=int, choices=(64, 128), default=64)
    args = parser.parse_args()
    require(args.pairs > 0, "positive pair count required")
    binary = args.binary.resolve(strict=True)
    print(json.dumps(dict(binary=hashlib.sha256(binary.read_bytes()).hexdigest(), runtime=PY,
                          sdk=hashlib.sha256((ROOT / "sdk/python/emda_db.py").read_bytes()).hexdigest(),
                          kernel=os.uname().release, pairs=args.pairs, mib=args.mib)), flush=True)
    for pair in range(args.pairs):
        modes = ["overwrite", "insert"]
        for mode in modes[::1 if pair % 2 == 0 else -1]:
            for replay in ([0, 1] if pair % 4 in (0, 3) else [1, 0]):
                result = trial(binary, mode, replay, args.mib)
                print(json.dumps(dict(pair=pair, mode=mode, replay=replay, **result)), flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["drive"]:
        drive(*sys.argv[2:])
    else:
        main()
