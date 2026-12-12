#!/usr/bin/env python3
"""Economy full-scan locality before and after reclaim, on a Linux Docker host.

run: <lab> holds src.tar (`git archive <commit>`) and scan_locality_probe.rs.
     Run with `python3 -I economy_scan_locality.py run <lab> <commit>`.
     It builds in a rust container, creates one economy fixture and then
     measures: scan, reclaim, scan, 1% updates, scan, 10% updates, scan,
     reclaim, scan. Measured processes get 2 CPUs, 64 MiB and no swap.
check: `python3 economy_scan_locality.py check <results.jsonl>` recomputes
     the expected digests from the fixture definition and checks every scan.

Only containers named after the lab are created. The lab is left in place.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

KEYS = 1_000_000
SCANS = 3
RUST = "rust:1-bookworm"
RUNTIME = "debian:bookworm-slim"


def permuted(i, keys):
    x = i
    while True:
        x = (x * 0x6D2B5) & 0xFFFFF
        x ^= x >> 11
        x = (x * 0x9E375 + 0x5EED) & 0xFFFFF
        x ^= x >> 9
        if x < keys:
            return x


def expected(keys, updates):
    """Digest of the ordered scan after the first `updates` updates."""
    versions = {permuted(i, keys): i + 1 for i in range(updates)}
    assert len(versions) == updates
    rows = sorted(
        ((n * 0x9E3779B97F4A7C15 % 2**64).to_bytes(8, "big") + n.to_bytes(8, "big"), n)
        for n in range(keys)
    )
    digest = hashlib.sha256()
    for key, n in rows:
        if n in versions:
            value = versions[n].to_bytes(8, "big") + b"\xa5" * 56
        else:
            value = bytes([n % 251]) * 64
        for part in (key, value):
            digest.update(len(part).to_bytes(8, "little"))
            digest.update(part)
    return digest.hexdigest()


def check(path):
    rows = [json.loads(line) for line in Path(path).read_text().splitlines()]
    scans = [r for r in rows if r["step"] == "scan"]
    if not __debug__:
        raise RuntimeError("checks require Python assertions")
    stages = {"0-loaded": 0, "1-reclaimed": 0, "2-updated-1pct": KEYS // 100,
              "3-updated-10pct": KEYS // 10, "4-reclaimed-again": KEYS // 10}
    assert [(r["state"], r["updates"], r["rep"]) for r in scans] == [
        (state, n, rep) for state, n in stages.items() for rep in range(1, SCANS + 1)
    ], "missing, duplicate or reordered scans"
    for row in rows:
        if row["step"] in ("scan", "update", "reclaim"):
            assert row["keys"] == KEYS and row["oom"] == row["oom_kill"] == 0
            if row["step"] != "reclaim":
                assert row["result"]["worker_errors"] == 0
    cache = {}
    for row in scans:
        updates = row["updates"]
        if updates not in cache:
            cache[updates] = expected(row["keys"], updates)
        assert row["result"]["scanned"] == row["keys"], row["state"]
        assert row["result"]["sha256"] == cache[updates], row["state"]
        assert row["oom_kill"] == 0, row["state"]
    print(f"{len(scans)} scans match the independent model")
    for state in dict.fromkeys(r["state"] for r in scans):
        group = [r["result"] for r in scans if r["state"] == state]
        med = lambda name: statistics.median(g[name] for g in group)
        print(
            f"{state:28} scan_s={med('scan_s'):8.3f} open_s={med('open_s'):6.3f} "
            f"scan_read_mib={med('scan_read_bytes') / 2**20:8.1f} "
            f"open_read_mib={med('open_read_bytes') / 2**20:6.1f} "
            f"peak_rss_mib={med('peak_rss_kib') / 1024:5.1f} n={len(group)}"
        )


def run(lab, commit):
    lab = Path(lab).resolve()
    if not __debug__ or not lab.name.startswith("emda-scanloc-"):
        raise ValueError("require emda-scanloc- lab and enabled assertions")
    user = f"{os.getuid()}:{os.getgid()}"
    out = (lab / "results.jsonl").open("x")

    def emit(row):
        out.write(json.dumps(row) + "\n")
        out.flush()
        print(json.dumps(row), flush=True)

    def docker(name, args, timeout):
        name = f"{lab.name}-{name}"
        try:
            return subprocess.run(
                ["docker", "run", "--rm", "--name", name, "--user", user, *args],
                check=True,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
            raise
        except subprocess.CalledProcessError as error:
            sys.stderr.write(error.stdout[-4000:] + error.stderr[-8000:])
            raise

    for part in ("build/src", "cargo", "target", "bin", "data/tmp"):
        (lab / part).mkdir(parents=True)
    subprocess.run(["tar", "-xf", lab / "src.tar", "-C", lab / "build/src"], check=True)
    shutil.copy(lab / "scan_locality_probe.rs", lab / "build/src/examples/")
    build = docker(
        "build",
        [
            "--cpus=2",
            "-v", f"{lab}:/lab",
            "-w", "/lab/build/src",
            "-e", "HOME=/lab",
            "-e", "CARGO_HOME=/lab/cargo",
            "-e", "CARGO_TARGET_DIR=/lab/target",
            RUST,
            "sh", "-ec",
            "rustc --version; cargo build --release --locked -j2 "
            "--example economy_index_bench --example scan_locality_probe",
        ],
        1800,
    )
    binaries = {}
    for name in ("economy_index_bench", "scan_locality_probe"):
        shutil.copy(lab / "target/release/examples" / name, lab / "bin" / name)
        binaries[name] = hashlib.sha256((lab / "bin" / name).read_bytes()).hexdigest()
    emit(
        {
            "step": "environment",
            "commit": commit,
            "source_tar_sha256": hashlib.sha256((lab / "src.tar").read_bytes()).hexdigest(),
            "rustc": build.stdout.strip(),
            "binaries": binaries,
            "kernel": os.uname().release,
            "host_cpus": os.cpu_count(),
            "filesystem": subprocess.check_output(
                ["findmnt", "-no", "FSTYPE,SOURCE,OPTIONS", "-T", lab], text=True
            ).strip(),
            "keys": KEYS,
        }
    )

    data = lab / "data"
    fixture = data / "fixture"
    fixture.mkdir()

    def files():
        return {
            str(p.relative_to(fixture)): [p.stat().st_size, p.stat().st_blocks * 512]
            for p in sorted(fixture.rglob("*"))
            if p.is_file()
        }

    def evict():
        # Only this fixture's files; no global cache operation.
        for path in fixture.rglob("*"):
            if path.is_file():
                with path.open("rb") as f:
                    os.fsync(f.fileno())
                    os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)

    mounts = [
        "--network", "none",
        "-v", f"{data}:/data",
        "-v", f"{lab}/bin:/probe:ro",
        "-e", "TMPDIR=/data/tmp",
    ]

    def measured(step, state, updates, command, **extra):
        evict()
        load = os.getloadavg()
        started = time.monotonic()
        done = docker(
            "measured",
            [
                "--cpus=2", "--memory=64m", "--memory-swap=64m", *mounts, RUNTIME,
                "sh", "-c",
                '"$@"; rc=$?; echo "cgroup_peak $(cat /sys/fs/cgroup/memory.peak)"; '
                "cat /sys/fs/cgroup/memory.events; "
                'sed "s/^/io /" /sys/fs/cgroup/io.stat; exit $rc',
                "sh", *command,
            ],
            1800,
        )
        wall = time.monotonic() - started
        lines = done.stdout.splitlines()
        pairs = dict(line.split()[:2] for line in lines[1:] if not line.startswith("io "))
        emit(
            {
                "step": step,
                "state": state,
                "keys": KEYS,
                "updates": updates,
                **extra,
                "result": json.loads(lines[0]) if lines[0].startswith("{") else lines[0],
                "container_wall_s": round(wall, 3),
                "cgroup_peak_bytes": int(pairs["cgroup_peak"]),
                "oom": int(pairs["oom"]),
                "oom_kill": int(pairs["oom_kill"]),
                "io_stat": [line[3:] for line in lines if line.startswith("io ")],
                "loadavg_before": load,
                "loadavg_after": os.getloadavg(),
                "files": files(),
            }
        )

    def scans(state, updates):
        for rep in range(1, SCANS + 1):
            measured(
                "scan", state, updates,
                ["/probe/scan_locality_probe", "scan", "/data/fixture", str(KEYS)],
                rep=rep,
            )

    def reclaim(state, updates):
        measured(
            "reclaim", state, updates,
            ["/probe/economy_index_bench", "economy", "/data/fixture", str(KEYS), "reclaim"],
        )

    def update(state, start, end):
        measured(
            "update", state, end,
            ["/probe/scan_locality_probe", "update", "/data/fixture", str(KEYS),
             str(start), str(end)],
        )

    started = time.monotonic()
    prepared = docker(
        "prepare",
        ["--cpus=2", *mounts, RUNTIME, "/probe/economy_index_bench", "economy",
         "/data/fixture", str(KEYS), "prepare"],
        1800,
    )
    emit(
        {
            "step": "prepare",
            "result": prepared.stdout.strip(),
            "container_wall_s": round(time.monotonic() - started, 3),
            "files": files(),
        }
    )
    scans("0-loaded", 0)
    reclaim("1-reclaimed", 0)
    scans("1-reclaimed", 0)
    update("2-updated-1pct", 0, KEYS // 100)
    scans("2-updated-1pct", KEYS // 100)
    update("3-updated-10pct", KEYS // 100, KEYS // 10)
    scans("3-updated-10pct", KEYS // 10)
    reclaim("4-reclaimed-again", KEYS // 10)
    scans("4-reclaimed-again", KEYS // 10)
    out.close()
    check(lab / "results.jsonl")


if __name__ == "__main__":
    if sys.argv[1] == "run":
        run(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "check":
        check(sys.argv[2])
    else:
        sys.exit(__doc__)
