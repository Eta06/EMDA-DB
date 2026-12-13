"""Run on macOS in a scratch directory with base and new binaries."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

if sys.platform != "darwin":
    raise SystemExit("wait4 peak RSS units here assume macOS")
keys = "1000000"
for fixture in ("regular", "inline"):
    Path(fixture).mkdir()
    subprocess.run(["./base", "economy", fixture, keys, "prepare"], check=True, stdout=sys.stderr)
    if fixture == "inline":
        subprocess.run(["./base", "economy-inline", fixture, keys, "reclaim"],
                       check=True, stdout=sys.stderr)
    for kib in (32, 4):
        env = dict(os.environ, EMDA_PROBE_CHECKPOINT_BLOCK_BYTES=str(kib * 1024))
        env.pop("EMDA_BENCH_BLOCK_CACHE_BYTES", None)
        for arm in ("base", "new"):
            line = subprocess.check_output(
                ["./" + arm, "economy", fixture, keys, "read"], env=env, text=True)
            fields = re.findall(r"blocks=(\d+) directory_kib=(\d+)", line)
            if len(fields) != 3 or len(set(fields)) != 1:
                raise ValueError(line)
            print(json.dumps(dict(arm=arm, fixture=fixture, kib=kib, blocks=int(fields[0][0]),
                                  directory_kib=int(fields[0][1]))), flush=True)
        for arm in ("base", "new", "new", "base") * 4:
            with open("trial.tmp", "w+") as output:
                t = time.monotonic()
                with subprocess.Popen(["./" + arm, "economy", fixture, keys, "cache-read"],
                                      env=env, stdout=output) as child:
                    _, status, usage = os.wait4(child.pid, 0)
                    child.returncode = os.waitstatus_to_exitcode(status)
                    if child.returncode:
                        raise RuntimeError(child.returncode)
                seconds = time.monotonic() - t
                output.seek(0)
                phases = [json.loads(line) for line in output]
            print(json.dumps(dict(arm=arm, fixture=fixture, kib=kib, seconds=seconds,
                                  cpu=usage.ru_utime + usage.ru_stime, rss=usage.ru_maxrss,
                                  phases=phases)), flush=True)
Path("trial.tmp").unlink()
