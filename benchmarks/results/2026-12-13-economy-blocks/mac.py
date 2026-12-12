"""Run with the release example in a private, empty macOS directory."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def trial(binary, size):
    env = dict(os.environ, EMDA_PROBE_CHECKPOINT_BLOCK_BYTES=str(size * 1024))
    env.pop("EMDA_BENCH_BLOCK_CACHE_BYTES", None)
    start = time.monotonic()
    # Use a file so waiting for rusage cannot deadlock on a full pipe.
    with open("trial.tmp", "w+") as output:
        with subprocess.Popen([binary, "economy", "fixture", "1000000", "cache-read"],
                              stdout=output, env=env) as child:
            _, status, usage = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(status)
            if child.returncode:
                raise RuntimeError(child.returncode)
        elapsed = time.monotonic() - start
        output.seek(0)
        phases = [json.loads(line) for line in output]
    if [p["phase"] for p in phases] != ["warmup", "wide", "hot"]:
        raise ValueError(phases)
    return dict(kib=size, cpu=usage.ru_utime + usage.ru_stime,
                rss=usage.ru_maxrss, seconds=elapsed, phases=phases)


if __name__ == "__main__":
    if sys.platform != "darwin" or any(Path.cwd().iterdir()):
        sys.exit("run in a fresh directory on macOS")
    exe = Path(sys.argv[1]).resolve(strict=True)
    subprocess.run([exe, "economy", "fixture", "1000000", "prepare"],
                   stdout=sys.stderr, check=True)
    orders = [(32, 16, 4, 8), (16, 8, 32, 4), (8, 4, 16, 32), (4, 32, 8, 16)]
    for i, order in enumerate(orders):
        for size in order:
            print(json.dumps(dict(round=i, **trial(exe, size))), flush=True)
    Path("trial.tmp").unlink()
