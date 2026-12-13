import json
import os
from pathlib import Path
import resource
import subprocess
import tempfile


def schedule(repeat=False):
    if repeat:
        for pair in range(10):
            for arm in (("base", "new") if pair % 2 == 0 else ("new", "base")):
                yield pair, "disk", "large", 4, 1024, arm
        return
    cells = [(fs, size, n) for fs in ("ram", "disk") for size in ("small", "large") for n in (1, 4)]
    for pair in range(6):
        for fs, size, n in cells[pair:] + cells[:pair]:
            keys = 384 if size == "large" else (8192 if fs == "ram" else 1024)
            for arm in (("base", "new") if pair % 2 == 0 else ("new", "base")):
                yield pair, fs, size, n, keys, arm


if __name__ == "__main__":
    import sys
    for pair, fs, size, n, keys, arm in schedule(sys.argv[1:] == ["--repeat"]):
        with tempfile.TemporaryDirectory(dir="/dev/shm" if fs == "ram" else Path.cwd()) as tmp:
            os.environ["TMPDIR"] = tmp
            cmd = [f"./{arm}-{size}", "economy-point", str(n), str(keys // n), "1", "--scale"]
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            data = subprocess.check_output(cmd)
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            row = json.loads(data)
            row.update(pair=pair, fs=fs, size=size, arm=arm,
                       cpu_s=(after.ru_utime-before.ru_utime)+(after.ru_stime-before.ru_stime))
            print(json.dumps(row, separators=(",", ":")), flush=True)
