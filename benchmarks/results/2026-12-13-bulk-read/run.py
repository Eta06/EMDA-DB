"""Run from the disposable lab alongside the patched example and pages.py."""
import hashlib
import json
import sys

import pages


def main():
    digest = hashlib.sha256(pages.PROBE.read_bytes()).hexdigest()
    data = pages.ROOT / "data" / "economy"
    if sys.argv[1:] == ["--prepare"]:
        data.mkdir(mode=0o700, parents=True)
        pages.run("economy", 768, "prepare")
        pages.run("economy", 768, "reclaim")
        return
    limit, batch, cycles = map(int, sys.argv[1:])
    if not data.is_dir() or batch not in (16, 64, 256):
        raise ValueError("missing prepared fixture or invalid batch size")
    for trial, arm in enumerate("ABBA" * cycles):
        row = pages.run("economy", limit, "read-stream", arm=(arm, batch))
        row.update(trial=trial, arm=arm, binary=digest, batch=batch)
        print(json.dumps(row, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
