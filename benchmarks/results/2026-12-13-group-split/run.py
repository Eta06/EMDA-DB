import json
import os
from pathlib import Path
import resource
import subprocess
import tempfile


ARMS = ("base", "keys", "buffer", "both")
# Each arm follows every other arm once and occupies every slot once.
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))


def schedule():
    cells = [(fs, size, n) for fs in ("ram", "disk") for size in ("small", "large") for n in (1, 4)]
    for pair in range(12):
        for fs, size, n in cells[pair % 8:] + cells[:pair % 8]:
            if pair >= 8 and (fs, size, n) != ("disk", "large", 4):
                continue
            keys = 8192 if (fs, size) == ("ram", "small") else 1024
            order = ORDERS[(pair + cells.index((fs, size, n))) % 4]
            for i in order:
                yield pair, fs, size, n, keys, ARMS[i]


def execute(trials):
    for pair, fs, size, n, keys, arm in trials:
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


if __name__ == "__main__":
    execute(schedule())
