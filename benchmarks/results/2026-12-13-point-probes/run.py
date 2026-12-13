"""From a private directory with both release builds, run paired point reads."""
import json
import os
from pathlib import Path
import subprocess

ORDER = ("base", "new", "new", "base") * 4


def run(arm):
    result = subprocess.check_output(
        [f"./{arm}.test", "compare_inline_session_reads", "--nocapture"], text=True)
    session = {}
    for line in result.splitlines():
        if line.startswith("PROBE,"):
            _, inline, case, reads, ns = line.split(",")
            if int(reads) != 262144:
                raise ValueError(line)
            session[inline + "_" + case] = int(ns)
    if len(session) != 4:
        raise ValueError(result)
    caches = {}
    for capacity in (8388608, 0):
        result = subprocess.check_output(
            [f"./{arm}.bench", "economy", "fixture", "500000", "cache-read"],
            env=dict(os.environ, EMDA_BENCH_BLOCK_CACHE_BYTES=str(capacity)), text=True)
        caches[str(capacity)] = [json.loads(line) for line in result.splitlines()]
    return dict(arm=arm, sessions_ns=session, caches=caches)


if __name__ == "__main__":
    Path("fixture").mkdir()
    subprocess.run(["./base.bench", "economy", "fixture", "500000", "prepare"],
                   check=True, stdout=subprocess.DEVNULL)
    for arm in ORDER:
        print(json.dumps(run(arm)), flush=True)
