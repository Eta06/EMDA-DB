"""Run in an empty Pi scratch directory with the indicated benchmark binaries."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

os.sched_setaffinity(0, {0, 1})
os.environ.update(TMPDIR=os.getcwd(), EMDA_BENCH_SQLITE_BUSY_TIMEOUT_SECONDS="15")
mode = sys.argv[1]
assert mode in ("pi", "default", "point")
engines = ["baseline", "point" if mode == "point" else "sqlite-store"]
for name in engines:
    print(name, hashlib.sha256(Path(name).read_bytes()).hexdigest(), flush=True)
with open(mode + ".jsonl", "x") as output:
    for clients in (3, 16):
        for turn in (1, 2, 3):
            for name in (engines[::-1] if turn == 2 else engines):
                engine = "sqlite" if name == "sqlite-store" else "emda"
                args = ["./" + name, engine, str(clients), "1000", "1", "--read-after-write"]
                if engine == "emda" and mode != "default":
                    args.append("--preallocated")
                result = json.loads(subprocess.check_output(args, timeout=120))
                assert result["verified_after_reopen"] == clients * 1000
                if engine == "sqlite":
                    assert result["sqlite_version"] == "3.54.1"
                if mode == "point":
                    result["variant"] = name
                values = sorted(x for row in result["samples_ns"] for x in row)
                assert len(values) == clients * 1000
                print(clients, turn, name if mode == "point" else engine,
                      round(clients * 1e12 / result["wall_ns"]),
                      *[round(values[len(values)*p//100]/1000, 1) for p in (50, 95, 99)],
                      result.get("pre_reopen_peak_rss_kib"), flush=True)
                print(json.dumps(result), file=output, flush=True)
