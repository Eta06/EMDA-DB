import hashlib
import json
import pages

digest = hashlib.sha256(pages.PROBE.read_bytes()).hexdigest()
orders = ("CRE", "REC", "ECR", "ERC", "RCE", "CER")
for phase in ("read-stream", "scan"):
    for trial, order in enumerate(orders):
        for arm in order:
            row = pages.run("sqlite" if arm == "E" else "economy-inline", 64, phase, arm=arm)
            row.update(trial=trial, arm=arm, sha256=digest, phase=phase)
            print(json.dumps(row, sort_keys=True), flush=True)
