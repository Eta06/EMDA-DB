"""Verify trial order and all full scans before summarizing elapsed times."""
from pathlib import Path
import math
from statistics import median
import sys

EXPECTED = "a54d5b5322ff1162b52298fe34dcf986d65aab4b9b369f8417eaa147ed4aa7d3"


def fields(line):
    return dict(pair.split("=", 1) for pair in line.split())


def summary(path):
    lines = path.read_text().splitlines()
    if len(lines) != 72:
        raise ValueError(f"{path}: expected 24 complete trials")
    print(path.name)
    for i, layout in enumerate(("ordered", "scattered", "inline")):
        engine = "economy-inline" if layout == "inline" else "economy"
        sizes = set()
        times = {"A": [], "B": []}
        for j, arm in enumerate("ABBABAAB"):
            k = i * 24 + j * 3
            if lines[k] != f"{layout} {arm}":
                raise ValueError(f"unexpected trial {lines[k]}")
            reclaim, scan = map(fields, lines[k+1:k+3])
            if not (reclaim["phase"] == "reclaim" and scan["phase"] == "scan"
                    and reclaim["engine"] == scan["engine"] == engine
                    and scan["keys"] == scan["scanned"] == reclaim["live_keys"] == "250000"
                    and scan["sha256"] == EXPECTED):
                raise ValueError(f"{path}: wrong engine, count or data in trial {k//3}")
            old, new = int(reclaim["old_bytes"]), int(reclaim["new_bytes"])
            if old <= 0 or not (old < new if layout == "scattered" else old == new):
                raise ValueError("unexpected initial state")
            sizes.add((old, new))
            sec = float(reclaim["seconds"])
            if sec <= 0 or not math.isfinite(sec):
                raise ValueError("invalid elapsed time")
            times[arm].append(sec * 1000)
        if len(sizes) != 1:
            raise ValueError("store sizes changed between trials")
        a, b = map(median, (times["A"], times["B"]))
        wins = sum(y < x for x, y in zip(times["A"], times["B"]))
        print(f"{layout} A={a:.2f}ms B={b:.2f}ms change={100*(b/a-1):+.2f}% B faster {wins}/4")


def check_linux(root):
    hashes = None
    for name in ("linux-control.txt", "linux-repeat-control.txt"):
        lines = (root / name).read_text().splitlines()
        for line, arm in zip(lines[:2], "AB"):
            digest, binary = line.split()
            if len(bytes.fromhex(digest)) != 32 or binary != f"trial/{arm}":
                raise ValueError("unexpected binary")
        if hashes is None:
            hashes = lines[:2]
        if hashes != lines[:2] or len(set(x.split()[0] for x in hashes)) != 2:
            raise ValueError("mismatched Linux builds")
        scans = [fields(x) for x in lines if x.startswith("phase=scan ")]
        if len(scans) != 3 or any(x["sha256"] != EXPECTED or x["scanned"] != "250000" for x in scans):
            raise ValueError("invalid Linux input data")
        start = lines.index(str(64 * 2**20))
        peak = int(lines[start+1])
        events = dict(x.split() for x in lines[start+2:])
        if not 0 < peak <= 64 * 2**20 or any(int(events[x]) for x in ("oom", "oom_kill", "oom_group_kill")):
            raise ValueError("unexpected memory pressure result")
        print(name, "peak bytes", peak, "max events", events["max"])


if __name__ == "__main__":
    root = Path(__file__).parent
    for name in sys.argv[1:] or ["results.txt", "replay.txt", "linux.txt", "linux-repeat.txt"]:
        summary(root / name)
    if len(sys.argv) == 1:
        check_linux(root)
