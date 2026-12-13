"""Isolated comparison of the Linux direct verification probe with buffered verification."""
import hashlib
import json

import model
import pages

if __name__ == "__main__":
    if pages.mmap.PAGESIZE != 4096 or model.N != pages.N:
        raise RuntimeError("unexpected page size or key count")
    expected = model.expected()
    digest = hashlib.sha256(pages.PROBE.read_bytes()).hexdigest()
    folder = pages.ROOT / "data" / "economy-inline"
    folder.mkdir(parents=True)
    pages.run("economy-inline", 768, "prepare")
    pages.run("economy-inline", 768, "reclaim")
    (folder.parent / "economy-point").symlink_to(folder, target_is_directory=True)
    for phase, limit, order in (("scan", 64, "BDDB"), ("read-stream", 384, "BDDBDBBD"),
                                ("read-stream", 64, "BDDBDBBDBDDB")):
        for trial, arm in enumerate(order):
            row = pages.run("economy-point", limit, phase, arm=arm)
            if phase == "scan" and row["result"]["sha256"] != expected:
                raise ValueError(row)
            row.update(trial=trial, arm=arm, binary=digest, phase=phase)
            print(json.dumps(row, sort_keys=True), flush=True)
