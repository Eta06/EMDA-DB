"""Disposable Linux file timing model. Never opens an EMDA store."""
import ctypes as C
import json
import os
import platform
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns as now

ATTR = "user.db.commit.v3"
ORDERS = ("ABDC", "BCAD", "CDBA", "DACB")
COUNT = 512


def require(ok):
    if not ok:
        raise ValueError("invalid trial")


def trial(path, size, arm, wait):
    width = 2 if arm in "CD" else 1
    data = bytes(range(256)) * (size // 256 + 1)
    records = [i.to_bytes(8, "little") + data[:size-8] for i in range(2*(COUNT+32))]
    expected = b"".join(records[:width*(COUNT+32)])
    rows = []
    with path.open("xb", buffering=0) as f:
        fd = f.fileno()
        require(f.write(bytes(28)) == 28)
        os.setxattr(fd, ATTR, bytes(36), os.XATTR_CREATE)
        os.fsync(fd)
        offset = 28
        for i in range(COUNT+32):
            first = records[i*width]
            if arm == "C":
                first += records[i*width+1]
            end = offset + width*size
            marker = bytes(28) + end.to_bytes(8, "little")
            start = now()
            require(f.write(first) == len(first))
            written = now()
            if arm in "BD" and wait(fd, offset, size, 1 | 2 | 4) != 0:
                raise OSError(C.get_errno(), "sync_file_range")
            drained = now()
            if arm == "D":
                require(f.write(records[i*width+1]) == size)
            os.setxattr(fd, ATTR, marker, os.XATTR_REPLACE)
            marked = now()
            os.fsync(fd)
            done = now()
            if i >= 32:
                rows.append([written-start, drained-written, marked-drained, done-marked])
            offset = end
    require(path.read_bytes() == bytes(28) + expected)
    require(os.getxattr(path, ATTR) == marker)
    path.unlink()
    return rows


def main():
    wait = C.CDLL(None, use_errno=True).sync_file_range
    wait.argtypes = (C.c_int, C.c_int64, C.c_int64, C.c_uint)
    wait.restype = C.c_int
    with TemporaryDirectory(dir=".") as tmp:
        for i, order in enumerate(ORDERS * 2):
            for size in ((110, 4142) if i % 2 == 0 else (4142, 110)):
                for arm in order:
                    rows = trial(Path(tmp) / "probe", size, arm, wait)
                    print(json.dumps(dict(kernel=platform.release(), size=size, arm=arm,
                                          cycle=i, ns=rows)), flush=True)


if __name__ == "__main__":
    main()
