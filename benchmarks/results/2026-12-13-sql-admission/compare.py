"""Validate trial data, normalize labels by binary digest and compare Linux runs."""
import json
from pathlib import Path
from statistics import median
import sys
import subprocess

ROOT = Path(__file__).resolve().parent
VERIFY = ROOT.parent / "2026-12-13-sql-linux" / "compare.py"


def read(name, cycles, reverse=False):
    path = ROOT / (name + ".json")
    subprocess.run([sys.executable, "-B", VERIFY, path], check=True, stdout=subprocess.DEVNULL)
    report = json.loads(path.read_text())
    labels = ("candidate", "baseline") if reverse else ("baseline", "candidate")
    if len(report["trials"]) != cycles * 4:
        raise ValueError(name)
    identity = ([report["inputs"][k] for k in labels], report["sdk_sha256"],
                report["rows"], report["seed"])
    # The driver labels the first binary 'baseline', including in the reverse run.
    pairs = []
    for i in range(0, len(report["trials"]), 2):
        pair = {t["arm"]: t["cells"] for t in report["trials"][i:i+2]}
        pairs.append(tuple(pair[label] for label in labels))
    return identity, pairs


def compare(name, pairs):
    print(name, len(pairs), "pairs")
    for schedule in ("repeated", "alternating", "rotating_three"):
        for key, get in [
            ("rps", lambda cell: cell["throughput_rps"]),
            ("cpu", lambda cell: cell["server_cpu"]["ms_per_1k_req"]),
            ("p99", lambda cell: cell["latency_us"]["p99"]),
        ]:
            old, new = [[get(p[i][schedule]) for p in pairs] for i in (0, 1)]
            delta = 100 * (median(new) / median(old) - 1)
            wins = sum(b > a if key == "rps" else b < a for a, b in zip(old, new))
            print(f"{schedule:15} {key} {delta:+.2f}% {wins}/{len(pairs)}")


if __name__ == "__main__":
    first, default = read("linux", 4)
    second, pinned = read("pinned", 8)
    third, reverse = read("reverse", 12, reverse=True)
    if first != second or second != third or first[0][0] == first[0][1]:
        raise ValueError("unmatched inputs or identical binaries")
    compare("default", default)
    compare("pinned", pinned)
    compare("reversed order", reverse)
    compare("all pinned", pinned + reverse)
