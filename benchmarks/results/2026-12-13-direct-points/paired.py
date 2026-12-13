"""Compare the baseline and candidate on the existing run.py fixture."""
import hashlib
import json

import model
import pages

if __name__ == "__main__":
    expected = model.expected()
    builds = {arm: pages.ROOT / name for arm, name in (("B", "economy_index_bench"), ("N", "candidate"))}
    hashes = {arm: hashlib.sha256(path.read_bytes()).hexdigest() for arm, path in builds.items()}
    if len(set(hashes.values())) != 2:
        raise RuntimeError("identical builds")
    for phase, limit, order in (("scan", 64, "BNNB"), ("read-stream", 384, "BNNBNBBN"),
                                ("read-stream", 64, "BNNBNBBNBNNB")):
        for trial, arm in enumerate(order):
            pages.PROBE = builds[arm]
            row = pages.run("economy-point", limit, phase, arm=arm)
            if phase == "scan" and row["result"]["sha256"] != expected:
                raise ValueError(row)
            row.update(trial=trial, arm=arm, binary=hashes[arm], phase=phase)
            print(json.dumps(row, sort_keys=True), flush=True)
