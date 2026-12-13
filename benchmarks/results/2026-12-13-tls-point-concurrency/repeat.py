"""Reverse the order for the four-reader cells, higher memory first."""
import hashlib
import json
import os
from pathlib import Path
import tempfile

from run import ROOT, trial


if __name__ == "__main__":
    os.umask(0o077)
    for limit in (256, 64):
        for i, arm in enumerate("BAAB" * 2):
            digest = hashlib.sha256((ROOT / arm).read_bytes()).hexdigest()
            with tempfile.TemporaryDirectory(dir=ROOT) as folder:
                row = trial(Path(folder).resolve(), arm, limit, 4)
            row.update(trial=i, binary=digest)
            print(json.dumps(row, separators=(",", ":")), flush=True)
