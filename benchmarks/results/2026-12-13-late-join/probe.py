"""Linux V3-shaped file experiment. Supply phase.py from the earlier probe."""
import ctypes
import json
import os
from pathlib import Path
import tempfile
from time import monotonic_ns as clock

from phase import NAME, WAIT_AFTER, WAIT_BEFORE, WRITE, WRITEBACK, marker


def append(fd, pos, data):
    if os.pwrite(fd, data, pos) != len(data):
        raise IOError("short append")


def sync(fd, end):
    os.setxattr(fd, NAME, marker(end), os.XATTR_REPLACE)
    os.fsync(fd)
    return clock()


def measure(fd, pos, a, b, lag, early):
    start = clock()
    append(fd, pos, a)
    if early and WRITEBACK(fd, pos, len(a), WAIT_BEFORE | WRITE | WAIT_AFTER):
        raise OSError(ctypes.get_errno(), "sync_file_range")
    check = clock()
    pos += len(a)
    # The second group is ready at a specified time relative to the first.
    # If it misses this one check it waits for a separate full sync.
    arrival = start + lag * 1000
    joined = bool(b and early and check >= arrival)
    if joined:
        append(fd, pos, b)
        pos += len(b)
    first = sync(fd, pos)
    last = first
    if b and not joined:
        while clock() < arrival:
            pass
        append(fd, pos, b)
        last = sync(fd, pos + len(b))
    return [check - start, first - start, last - start, int(joined)]


def trial(lag, early, count=512, warmup=32):
    a = b"a" * 220
    b = b"b" * 220 if lag else b""
    expected = bytes(28) + (a + b) * (count + warmup)
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        path = Path(tmp) / "probe"
        samples = []
        with path.open("xb", buffering=0) as f:
            fd = f.fileno()
            append(fd, 0, bytes(28))
            os.setxattr(fd, NAME, marker(28), os.XATTR_CREATE)
            os.fsync(fd)
            for i in range(warmup + count):
                sample = measure(fd, 28 + i * (len(a) + len(b)), a, b, lag, early)
                if i >= warmup:
                    samples.append(sample)
        if path.read_bytes() != expected or os.getxattr(path, NAME) != marker(len(expected)):
            raise ValueError("reopen mismatch")
    return dict(lag_us=lag, early=early, samples=samples)


if __name__ == "__main__":
    for cycle in range(3):
        for lag in ([0, 100, 150, 200] if cycle != 1 else [200, 150, 100, 0]):
            for early in (False, True, True, False):
                print(json.dumps(trial(lag, early), separators=(",", ":")), flush=True)
