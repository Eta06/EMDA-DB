"""Separate diagnostic with untimed directory observations after each ACK."""
from compare import drill, load, trial
import hashlib
import json
from pathlib import Path
import sys
import tempfile


def state(root):
    files = list(root.rglob("*"))
    log, = [p for p in files if p.name == "records.log"]
    return log.stat().st_size, sum(p.name.endswith(".emda-run") for p in files)


def observe(arm, root, sdk, binary, size, groups, ca):
    events = []
    original = sdk.Session.kv_put_many

    def watch(session, entries):
        original(session, entries)
        events.append(state(root))

    sdk.Session.kv_put_many = watch
    try:
        rows = [(f"k{i:07}", hashlib.shake_256(i.to_bytes(8, "big")).digest(size))
                for i in range(groups * 16)]
        record = trial(binary, sdk, "economy", rows, 16, ca, root, True)
    finally:
        sdk.Session.kv_put_many = original
    windows = record["windows"]
    slow = max(range(groups), key=lambda i: windows[i][1] - windows[i][0])
    changes = [i for i in range(1,groups) if events[i][1] != events[i-1][1]]
    start,end = windows[slow]
    sync, = [(a,b) for a,b in record["syncs"] if start <= a < b <= end]
    print(json.dumps(dict(arm=arm, size=size, groups=groups, verified=record["verified"],
                          slowest=slow+1, changes=[i+1 for i in changes],
                          before=events[slow-1], after=events[slow],
                          elapsed_ns=end-start, pre_sync_ns=sync[0]-start,
                          sync_ns=sync[1]-sync[0])), flush=True)
    if changes != [slow] or not (slow == 1023 or events[slow-1][0] <= 64 << 20 < events[slow][0]):
        raise ValueError("unexpected publication boundary")


with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    drill.generate_self_signed_tls(base / "tls", [])
    for arm, binary, source in zip("AB", sys.argv[1:], (Path("old"), Path.cwd()), strict=True):
        for size, groups in [(4096,1024),(3584,1184),(6144,704)]:
            with tempfile.TemporaryDirectory(dir=base) as folder:
                observe(arm, Path(folder), load(arm,source), Path(binary).resolve(), size, groups, base/"tls/cert.pem")
