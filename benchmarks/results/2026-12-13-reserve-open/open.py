"""Compare reserve initialization on identical million-key stores."""
from pathlib import Path
import lab

lab.PROBE = Path.cwd() / "baseline"
for fixture in ("plain", "inline"):
    (Path("data") / fixture).mkdir(parents=True, mode=0o700)
    lab.invoke(fixture, "prepare")
    if fixture == "inline":
        lab.invoke(fixture, "reclaim")
for trial, order in enumerate(("ABCD", "DCBA")):
    for arm in order:
        lab.PROBE = Path.cwd() / ("baseline" if arm in "AC" else "candidate")
        inline = arm in "CD"
        lab.invoke("inline" if inline else "plain", "read-base", arm=arm, trial=trial,
                   block=4 if inline else None, cache=0 if inline else None)
