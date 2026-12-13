"""Run beside A.py and B.py with python -B encode.py."""
import gc
import hashlib
import json
import platform
from pathlib import Path
from statistics import median
import time
import tracemalloc

import A
import B


def encoder(sdk, rows):
    client = object.__new__(sdk.Client)
    client._project, client._credential, client._token = "app", "admin", "ab" * 32
    return lambda: client._encode_request(sdk._kv_put_many_operation(rows), None)


def run(width, size, kind):
    rows = [(f"key{i}", kind(hashlib.shake_256(bytes([i])).digest(size))) for i in range(width)]
    encoders = {s.__name__: encoder(s, rows) for s in (A, B)}
    reference = encoders["A"]()
    peaks = {}
    timings = {"A": [], "B": []}
    for arm, encode in encoders.items():
        for _ in range(100):
            if encode() != reference:
                raise ValueError("frame mismatch")
        gc.collect()
        tracemalloc.start()
        actual = encode()
        peaks[arm] = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        if actual != reference:
            raise ValueError("frame mismatch")
    for arm in "ABBA" * 5:
        encode = encoders[arm]
        start = time.process_time_ns()
        for _ in range(1000):
            actual = encode()
        timings[arm].append((time.process_time_ns() - start) / 1e6)
        if actual != reference:
            raise ValueError("frame mismatch")
    return dict(width=width, size=size, kind=kind.__name__, peak=peaks, us=timings,
                median_us={k: median(v) for k, v in timings.items()},
                frame_sha256=hashlib.sha256(reference).hexdigest())


print(json.dumps(dict(python=platform.python_version(), arch=platform.machine(),
                      sdk={s.__name__: hashlib.sha256(Path(s.__file__).read_bytes()).hexdigest()
                           for s in (A, B)},
                      results=[run(n, size, kind) for kind in (bytes, bytearray)
                               for n, size in ((16, 64), (1, 512), (16, 512), (16, 4096),
                                               (64, 2000), (1, 65536), (1, 65537), (1, 130000))]), indent=2))
