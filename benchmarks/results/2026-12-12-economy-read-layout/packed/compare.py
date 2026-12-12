"""Compare release binaries against the same stores from lab.py."""
from pathlib import Path

import lab

for trial, order in enumerate(("ABC", "BCA", "CAB", "CBA", "ACB", "BAC")):
    for arm in order:
        lab.PROBE = Path.cwd() / ("compact" if arm == "C" else "economy_index_bench")
        if arm == "A":
            lab.invoke("sqlite", "read-base", arm=arm, trial=trial)
        else:
            lab.invoke("inline", "read-base", arm=arm, trial=trial, block=4, cache=0)
