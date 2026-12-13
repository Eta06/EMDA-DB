"""Time fresh test processes in balanced order, checking each sample."""
import json
from pathlib import Path
import subprocess
import sys

a, b = sys.argv[1:]
path = Path(f"{a}-{b}.jsonl")
with path.open("x") as f:
    for arm in (a, b, b, a) * 4:
        out = subprocess.check_output(
            ["./" + arm, "compare_inline_session_reads", "--nocapture"], text=True
        )
        trial = {}
        for line in out.splitlines():
            if line.startswith("PROBE,"):
                _, case, inline, kind, n, ns = line.split(",")
                label = f"{case}_{inline}_{kind}"
                if int(n) != 262144 or int(ns) <= 0 or label in trial:
                    raise ValueError(line)
                trial[label] = int(ns)
        if len(trial) != 16:
            raise ValueError(out)
        print(json.dumps(dict(arm=arm, times=trial)), file=f, flush=True)
