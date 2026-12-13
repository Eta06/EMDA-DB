"""Use the second experimental binary with the original prepared files."""
import hashlib
import json
import sys
import pages

digest = hashlib.sha256(pages.PROBE.read_bytes()).hexdigest()
if sys.argv[1:] == ["--paired"]:
    phases = ("read-stream",)
    order = "REERREERREER"
elif not sys.argv[1:]:
    phases = ("read-stream", "scan")
    order = "CRRCCRRCCRRC"
else:
    sys.exit("usage: advice.py [--paired]")
for phase in phases:
    for trial, arm in enumerate(order):
        row = pages.run("sqlite" if arm == "E" else "economy-inline", 64, phase, arm=arm)
        row.update(trial=trial, arm=arm, sha256=digest, phase=phase)
        print(json.dumps(row, sort_keys=True), flush=True)
