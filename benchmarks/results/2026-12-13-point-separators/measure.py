"""Run in an empty private folder containing base and new on macOS."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

if sys.platform != "darwin":
    raise SystemExit("requires macOS wait4 RSS units")
digests = {arm: hashlib.sha256(Path(arm).read_bytes()).hexdigest() for arm in ("base", "new")}
order = ["base", "new", "new", "base"]

def run(arm, phase, folder, count, engine="economy-point"):
    args = ["./" + arm, engine, str(folder), str(count), phase]
    with tempfile.TemporaryFile(mode="w+") as out:
        start = time.monotonic()
        with subprocess.Popen(args, stdout=out) as child:
            _, status, usage = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(status)
            if child.returncode:
                raise subprocess.CalledProcessError(child.returncode, args)
        wall = time.monotonic() - start
        out.seek(0)
        line = out.read().strip()
    print(json.dumps(dict(arm=arm, sha256=digests[arm], phase=phase,
                          wall=wall, cpu=usage.ru_utime + usage.ru_stime,
                          peak_kib=usage.ru_maxrss // 1024, output=line)), flush=True)

if sys.argv[1:] == ["--prepare"]:
    Path("million").mkdir()
    for phase in ("prepare", "reclaim"):
        run("base", phase, "million", 1000000, "economy-inline")
elif not sys.argv[1:]:
    for arm in order * 3:
        for phase in ("read", "verify-grown", "scan"):
            run(arm, phase, "million", 1000000)
    for arm in order:
        with tempfile.TemporaryDirectory(dir=".") as folder:
            for phase in ("prepare", "reclaim"):
                run("base", phase, folder, 100000)
            for phase in ("maint", "verify-maint", "reclaim", "verify-maint"):
                run(arm, phase, folder, 100000)
            run("new" if arm == "base" else "base", "verify-maint", folder, 100000)
else:
    raise SystemExit("run --prepare once, then run without arguments")
