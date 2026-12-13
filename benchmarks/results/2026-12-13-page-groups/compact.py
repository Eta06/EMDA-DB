"""Run after pages.py and VACUUM INTO, in the same private lab."""
import hashlib
import json
import pages

digest = hashlib.sha256(pages.PROBE.read_bytes()).hexdigest()
for phase in ("scan", "read-stream"):
    for trial, order in enumerate(("CE", "EC", "EC", "CE", "CE", "EC")):
        for arm in order:
            kind = "economy-inline" if arm == "C" else "sqlite"
            row = pages.run(kind, 64, phase, arm=arm)
            row.update(trial=trial, arm=arm, sha256=digest, phase=phase)
            print(json.dumps(row, sort_keys=True), flush=True)
