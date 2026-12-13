"""Disposable Linux lab. Run from the directory containing both server builds."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

import pages

CLIENT = "python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d"
ROOT = Path.cwd()
SOURCE = ROOT / "rebuilt"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=120).strip()


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def config(lab):
    client = lab / "client"
    client.mkdir(mode=0o700)
    for source in (ROOT / "client.py", ROOT / "sdk/python/emda_db.py"):
        shutil.copyfile(source, client / source.name)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-addext", "basicConstraints=critical,CA:FALSE",
                    "-addext", "keyUsage=critical,digitalSignature",
                    "-addext", "extendedKeyUsage=serverAuth", "-keyout", lab / "key.pem",
                    "-out", lab / "cert.pem"], capture_output=True, check=True)
    shutil.copyfile(lab / "cert.pem", client / "cert.pem")
    token = secrets.token_bytes(32)
    (client / "token").write_text(token.hex())
    project = dict(id="points", max_in_flight=16, idle_timeout_ms=60000,
                   max_live_keys_per_store=2048, data_log_bytes=256 << 10,
                   sql_log_bytes=64 << 10, economy_data_bytes=1 << 30,
                   credentials=[dict(id="owner", role="admin", expires_unix_seconds=4102444800,
                                     token_sha256=hashlib.sha256(token).hexdigest())])
    (lab / "server.json").write_text(json.dumps(dict(
        bind="127.0.0.1:0", data_root="/lab/projects", tls_cert="/lab/cert.pem",
        tls_key="/lab/key.pem", max_connections=32, max_concurrent_wakes=4, max_queued_wakes=8,
        timeout_ms=15000, projects=[project])))


def counters(pid):
    group = Path("/sys/fs/cgroup") / Path(f"/proc/{pid}/cgroup").read_text().strip().split("::")[1].lstrip("/")
    events = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
    result = {k: int((group / k).read_text()) for k in
              ("memory.peak", "memory.max", "memory.swap.max")}
    result.update({key: int(events[key]) for key in ("oom", "oom_kill", "max")})
    for name, key in (("io", "read_bytes:"), ("status", "VmHWM:")):
        result[key[:-1]] = int(next(line.split()[1] for line in
            Path(f"/proc/{pid}/{name}").read_text().splitlines() if line.startswith(key)))
    cpu = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
    result["cpu_us"] = int(cpu["usage_usec"])
    return result


def execute(lab, arm, limit, readers):
    cid = docker("run", "-d", "--pull=never", "--network=none", "--cpus=2",
                 f"--memory={limit}m", f"--memory-swap={limit}m",
                 "-v", f"{lab}:/lab", "-v", f"{ROOT / arm}:/server:ro",
                 pages.IMAGE, "/server", "/lab/server.json")
    try:
        until = time.monotonic() + 25
        while True:
            ready = [s for s in docker("logs", cid).splitlines() if s.startswith("READY 127.0.0.1:")]
            if ready:
                break
            require(docker("inspect", "-f", "{{.State.Running}}", cid) == "true"
                    and time.monotonic() < until, "server startup failed")
            time.sleep(.05)
        pid = int(docker("inspect", "-f", "{{.State.Pid}}", cid))
        client = "emda-client-" + cid[:16]
        try:
            raw = docker("run", "--rm", "--pull=never", "--name", client, "--network=container:" + cid,
                         "-v", f"{lab / 'client'}:/client:ro", CLIENT, "python", "-B",
                         "/client/client.py", ready[0].split(":")[-1], str(readers))
        except subprocess.TimeoutExpired:
            docker("rm", "-f", client)
            raise
        result = json.loads(raw)
        counts = counters(pid)
        require(counts["memory.max"] == limit * 2**20 and counts["memory.swap.max"] == 0
                and counts["oom"] == counts["oom_kill"] == 0, "cgroup checks failed")
        docker("stop", "-t", "20", cid)
        require(docker("inspect", "-f", "{{.State.ExitCode}} {{.State.OOMKilled}}", cid)
                == "0 false", "unclean exit")
        logs = subprocess.check_output(["docker", "logs", cid], stderr=subprocess.STDOUT,
                                       text=True, timeout=15)
        stats = [json.loads(line.split(" ", 1)[1]) for line in logs.splitlines()
                 if line.startswith("ECONOMY_STATS ")]
        require(len(stats) == 1, "missing shutdown statistics")
        counts["economy"] = stats[0]
        require(stats[0]["grouped_records"] == (600 if readers else 0)
                and not any(stats[0][k] for k in ("refused", "failed_groups", "worker_errors")),
                "unexpected commit or worker statistics")
        return result, counts
    finally:
        docker("rm", "-f", cid)


def trial(lab, arm, limit, readers):
    config(lab)
    project = lab / "projects/points"
    project.mkdir(mode=0o700, parents=True)
    data = project / "data"
    shutil.copytree(SOURCE, data)
    data.chmod(0o700)
    for path in data.rglob("*"):
        if path.is_file():
            with path.open("rb") as f:
                os.fsync(f.fileno())
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    before = pages.residency(data)
    require(before and all(not item["resident"] for item in before.values()), "warm fixture")
    result, load = execute(lab, arm, limit, readers)
    verified, restart = execute(lab, arm, limit, 0)
    require(verified == {"reopened": 600}, "wrong verification count")
    return dict(arm=arm, limit=limit, readers=readers, before=before, load=load,
                restart=restart, **verified, **result)


def main():
    os.umask(0o077)
    if sys.argv[1:] == ["prepare"]:
        (ROOT / "data/economy").mkdir(parents=True)
        pages.PROBE = ROOT / "prepare"
        for phase in ("prepare", "reclaim"):
            pages.run("economy", 768, phase)
        return
    if sys.argv[1:] == ["stage"]:
        # The fixture's original selection is bound to /data/store. Rebuild
        # once at the server's actual absolute path for both arms.
        SOURCE.mkdir(mode=0o700)
        for name in ("commit.state", "records.log", "store.lock"):
            shutil.copy2(ROOT / "data/economy/store" / name, SOURCE / name)
            (SOURCE / name).chmod(0o600)
        docker("run", "--rm", "--pull=never", "--network=none", "--cpus=2",
               "--memory=768m", "--memory-swap=768m",
               "-v", f"{SOURCE}:/lab/projects/points/data", "-v", f"{ROOT / 'seed'}:/server:ro",
               pages.IMAGE, "/server", "rebuild-economy-data", "/lab/projects/points/data")
        return
    require(sys.argv[1:] in (["smoke"], ["run"]), "use prepare, stage, smoke or run")
    arms = "A" if sys.argv[1] == "smoke" else "ABBA" * 2
    for readers, limit in [(4, 64), (4, 256), (1, 64), (1, 256)]:
        for i, arm in enumerate(arms):
            digest = hashlib.sha256((ROOT / arm).read_bytes()).hexdigest()
            with tempfile.TemporaryDirectory(dir=ROOT) as folder:
                row = trial(Path(folder).resolve(), arm, limit, readers)
            row.update(trial=i, binary=digest)
            print(json.dumps(row, separators=(",", ":")), flush=True)
            if arms == "A":
                return


if __name__ == "__main__":
    main()
