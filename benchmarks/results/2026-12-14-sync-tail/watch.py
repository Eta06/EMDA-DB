"""Measure same-filesystem append, xattr and sync against independent sleep gaps."""
import json
import os
from pathlib import Path
from threading import Event, Thread
from time import monotonic_ns as now

stop = Event()
gaps = []
samples = []
clock = Path("/proc/self/timens_offsets").read_text()
if clock.split()[:3] != ["monotonic", "0", "0"]:
    raise ValueError(clock)


def beat():
    begin = now()
    while not stop.wait(.01):
        end = now()
        if end - begin >= 20_000_000:
            gaps.append((begin, end - begin))
        begin = end


thread = Thread(target=beat)
thread.start()
try:
    with open("work/control", "xb", buffering=0) as f:
        while not Path("finished").exists():
            start = now()
            if f.write(bytes(110)) != 110:
                raise RuntimeError("short control write")
            written = now()
            os.setxattr(f.fileno(), "user.sync_probe", len(samples).to_bytes(36, "little"))
            marked = now()
            os.fsync(f.fileno())
            end = now()
            samples.append((start, written - start, marked - written, end - marked))
            if len(samples) >= 10_000:
                raise RuntimeError("probe exceeded limit")
            stop.wait(.1)
finally:
    stop.set()
    thread.join()
Path("host.json").write_text(json.dumps(dict(clock=clock, gaps=gaps, samples=samples)))
