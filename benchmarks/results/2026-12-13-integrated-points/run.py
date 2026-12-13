"""Run in a fresh private Linux working directory next to pages.py."""
import hashlib
import json
import pages

if pages.mmap.PAGESIZE != 4096:
    raise RuntimeError("requires 4 KiB pages")
folder = pages.ROOT / "data" / "economy-inline"
folder.mkdir(parents=True)
pages.run("economy-inline", 768, "prepare")
pages.run("economy-inline", 768, "reclaim")
(folder.parent / "economy-point").symlink_to(folder, target_is_directory=True)
digest = hashlib.sha256(pages.PROBE.read_bytes()).hexdigest()
for phase in ("scan", "read-stream"):
    for trial, arm in enumerate("BPPBPBBP"):
        kind = "economy-inline" if arm == "B" else "economy-point"
        row = pages.run(kind, 64, phase, arm=arm)
        print(json.dumps(dict(row, trial=trial, arm=arm, phase=phase, binary=digest)), flush=True)
