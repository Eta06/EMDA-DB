"""Linux-only synthetic file benchmark. Run on a disposable disk-backed directory."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import tempfile
from time import monotonic_ns
import zlib

NAME = "user.db.commit.v3"
LIB = ctypes.CDLL(None, use_errno=True)
I, L = ctypes.c_int, ctypes.c_int64
LIB.fallocate.argtypes = [I, I, L, L]
LIB.sync_file_range.argtypes = [I, L, L, ctypes.c_uint]
KEEP_SIZE, WRITE = 1, 2
ARMS = ("control", "reserve", "hint", "both")


def marker(end):
    data = b"probe-v3" + bytes(16) + end.to_bytes(8, "little")
    return data + zlib.crc32(data).to_bytes(4, "little")


def trial(size, arm, count=512, warmup=32):
    header = bytes(28)
    end = len(header) + size * (count + warmup)
    # Generate distinct bytes once per record, outside each timed region.
    records = [hashlib.shake_256(i.to_bytes(8, "little")).digest(size)
               for i in range(count + warmup)]
    samples = []
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        path = Path(tmp) / "probe"
        with path.open("xb", buffering=0) as file:
            fd = file.fileno()
            if file.write(header) != len(header):
                raise IOError("short header")
            os.setxattr(fd, NAME, marker(len(header)))
            os.fsync(fd)
            start = monotonic_ns()
            if arm in ("reserve", "both"):
                if LIB.fallocate(fd, KEEP_SIZE, 0, end):
                    raise OSError(ctypes.get_errno(), "fallocate")
                os.fsync(fd)
            setup = monotonic_ns() - start
            initial = os.fstat(fd)
            if initial.st_size != len(header):
                raise ValueError("reserve changed EOF")
            for i, payload in enumerate(records):
                pos = len(header) + i * size
                witness = marker(pos + size)
                start = monotonic_ns()
                if os.pwrite(fd, payload, pos) != size:
                    raise IOError("short write")
                if arm in ("hint", "both") and LIB.sync_file_range(fd, pos, size, WRITE):
                    raise OSError(ctypes.get_errno(), "sync_file_range")
                os.setxattr(fd, NAME, witness)
                sync = monotonic_ns()
                os.fsync(fd)
                done = monotonic_ns()
                samples.append((sync - start, done - sync))
        with path.open("rb") as check:
            if check.read(len(header)) != header or any(check.read(size) != r for r in records):
                raise ValueError("reopened bytes differ")
            if check.read(1) or os.getxattr(check.fileno(), NAME) != marker(end):
                raise ValueError("reopened boundary differs")
    return dict(size=size, arm=arm, setup_ns=setup, initial_blocks=initial.st_blocks,
                warmup=warmup, samples_ns=samples)


if __name__ == "__main__":
    for cycle in range(2):
        for row in range(4):
            for size in ((110, 4142, 65582) if (cycle + row) % 2 == 0 else (65582, 4142, 110)):
                for offset in (0, 1, 3, 2):
                    arm = ARMS[(row + offset) % 4]
                    print(json.dumps(trial(size, arm), separators=(",", ":")), flush=True)
