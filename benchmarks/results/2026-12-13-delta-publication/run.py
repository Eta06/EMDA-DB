"""Run in a private macOS scratch directory after moving fixture to backup."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if sys.platform != "darwin" or sys.argv[1:] not in ([], ["trace"]):
    raise SystemExit("usage on macOS: python3 run.py [trace]")
arms = ["trace"] * 8 if sys.argv[1:] else ["base", "new", "new", "base"] * 12
if not Path("backup/store/checkpoint.selection").is_file():
    raise SystemExit("prepare the disposable backup first")

for arm in arms:
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        # The absolute base path is stored in the manifest. Each independent
        # copy must occupy the same private pathname as the original.
        Path("fixture").mkdir()
        subprocess.run(["cp", "-cR", "backup/.", "fixture"], check=True)
        with tempfile.TemporaryFile(mode="w+") as out, tempfile.TemporaryFile(mode="w+") as err:
            with subprocess.Popen(
                ["./" + arm, "fixture/store", "check"], stdout=out, stderr=err
            ) as child:
                _, status, usage = os.wait4(child.pid, 0)
                child.returncode = os.waitstatus_to_exitcode(status)
                if child.returncode:
                    err.seek(0)
                    raise RuntimeError(err.read())
            out.seek(0)
            err.seek(0)
            print(json.dumps(dict(
                arm=arm,
                sha256=hashlib.sha256(Path(arm).read_bytes()).hexdigest(),
                publish_us=int(out.read()),
                rss_kib=usage.ru_maxrss // 1024,
                cpu_us=round(1e6 * (usage.ru_utime + usage.ru_stime)),
                stages=err.read().strip(),
            )), flush=True)
        os.rename("fixture", Path(tmp) / "completed")
