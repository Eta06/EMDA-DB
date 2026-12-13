"""macOS arm64 control, run from a disposable APFS lab."""
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path


def run(arm, folder, phase):
    output = subprocess.check_output(["./" + arm, "economy", folder, "500000", phase], text=True)
    return [json.loads(line) for line in output.splitlines()]


def main():
    digest = {arm: hashlib.sha256(Path(arm).read_bytes()).hexdigest() for arm in "AB"}
    if digest["A"] == digest["B"]:
        raise ValueError("identical binaries")
    for i, arm in enumerate("ABBA" * 3):
        cache = run(arm, "data", "cache-read")
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            folder = tmp + "/trial"
            subprocess.run(["cp", "-cR", "data", folder], check=True)
            mixed, = run(arm, folder, "contention")
        row = dict(arm=arm, trial=i, sha=digest[arm], cache=cache, mixed=mixed)
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
