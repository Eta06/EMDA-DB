"""Run in a new private Linux lab with the built tools and pages.py."""
import hashlib
import json
import subprocess
import sys

import model
import pages

ARMS = {"A": "economy", "P": "economy-point", "E": "sqlite"}
ORDERS = ("APE", "PEA", "EAP", "EPA", "PAE", "AEP")


def setup():
    data = pages.ROOT / "data"
    data.mkdir(mode=0o700)
    for kind in ("economy", "economy-inline", "sqlite"):
        (data / kind).mkdir(mode=0o700)
        pages.run(kind, 768, "prepare")
        if kind != "sqlite":
            pages.run(kind, 768, "reclaim")
    (data / "economy-point").symlink_to("economy-inline", target_is_directory=True)
    (data / "compact").mkdir(mode=0o700)
    subprocess.run(["docker", "run", "--rm", "--pull=never", "--network=none",
                    "--cpus=2", "--memory=768m", "--memory-swap=768m",
                    "-v", f"{pages.ROOT}:/lab", "-w", "/lab", pages.IMAGE,
                    "./vacuum"], stdout=sys.stderr, check=True)


if __name__ == "__main__":
    if pages.mmap.PAGESIZE != 4096 or pages.N != model.N:
        raise RuntimeError("unexpected fixture size or page size")
    digest = hashlib.sha256(pages.PROBE.read_bytes()).hexdigest()
    expected = model.expected()
    setup()
    for phase in ("scan", "read-stream"):
        for trial, order in enumerate(ORDERS):
            for arm in order:
                row = pages.run(ARMS[arm], 64, phase, arm=arm)
                if phase == "scan" and row["result"]["sha256"] != expected:
                    raise ValueError(row)
                row.update(trial=trial, arm=arm, binary=digest, phase=phase)
                print(json.dumps(row, sort_keys=True), flush=True)
