"""Persist one armed receipt on a controller independent of the test host."""
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    path = Path(sys.argv[1])
    with subprocess.Popen(sys.argv[2:], stdout=subprocess.PIPE, text=True) as child:
        try:
            receipt = json.loads(child.stdout.readline())
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as file:
                json.dump(receipt, file)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            print(f"Saved {receipt['mode']} {receipt['phase']} receipt to {path}", flush=True)
            status = child.wait()
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    expected = 0 if receipt["mode"] == "simulated" else 255
    if status != expected:
        raise SystemExit(f"Unexpected observer exit {status}; expected {expected}")


if __name__ == "__main__":
    main()
