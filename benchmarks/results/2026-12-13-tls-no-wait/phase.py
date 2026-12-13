"""Linux file timing control only. Does not produce a database."""
import ctypes
import json
import os
from pathlib import Path
from statistics import median
import tempfile
from time import monotonic_ns
import zlib

NAME = "user.db.commit.v3"
WRITEBACK = ctypes.CDLL(None, use_errno=True).sync_file_range
WRITEBACK.argtypes = [ctypes.c_int, ctypes.c_int64, ctypes.c_int64, ctypes.c_uint]
WRITEBACK.restype = ctypes.c_int
WAIT_BEFORE, WRITE, WAIT_AFTER = 1, 2, 4


def marker(end):
    raw = b"probe-v3" + bytes(16) + end.to_bytes(8, "little")
    return raw + zlib.crc32(raw).to_bytes(4, "little")


def append(fd, pos, payload, drain):
    witness = marker(pos + len(payload))
    start = monotonic_ns()
    if os.pwrite(fd, payload, pos) != len(payload):
        raise IOError("short append")
    wrote = monotonic_ns()
    if drain and WRITEBACK(fd, pos, len(payload), WAIT_BEFORE | WRITE | WAIT_AFTER):
        raise OSError(ctypes.get_errno(), "sync_file_range")
    flushed = monotonic_ns()
    os.setxattr(fd, NAME, witness)
    marked = monotonic_ns()
    os.fsync(fd)
    done = monotonic_ns()
    return (wrote-start, flushed-wrote, marked-flushed, done-marked, done-start)


def trial(size, drain, count=512, warmup=32):
    samples = []
    payload = (b"x" * (size-1)) + b"y"
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        path = Path(tmp) / "probe"
        with path.open("xb", buffering=0) as f:
            if f.write(bytes(28)) != 28:
                raise IOError("short header")
            os.setxattr(f.fileno(), NAME, marker(28))
            os.fsync(f.fileno())
            for i in range(count + warmup):
                sample = append(f.fileno(), 28 + size*i, payload, drain)
                if i >= warmup:
                    samples.append(sample)
        expected = bytes(28) + payload * (count + warmup)
        if path.read_bytes() != expected or os.getxattr(path, NAME) != marker(len(expected)):
            raise ValueError("reopen mismatch")
    metrics = {}
    for key, col in zip(("append", "range", "xattr", "fsync", "total"), zip(*samples), strict=True):
        metrics[key] = dict(p50=median(col)/1000, p99=sorted(col)[(99*count-1)//100]/1000)
    return dict(bytes=size, drain=drain, measured=count, warmup=warmup, us=metrics)


if __name__ == "__main__":
    for size in (110, 220):
        for drain in [False, True, True, False] * 3:
            print(json.dumps(trial(size, drain)), flush=True)
