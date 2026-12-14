"""Compare two local SDKs with a transport that captures the encoded PUT."""
import hashlib
import json
from pathlib import Path
import platform
import statistics
import time
import tracemalloc

import A
import B


def encoder(sdk, value):
    client = object.__new__(sdk.Client)
    client._project, client._credential, client._token = "app", "admin", "ab" * 32

    def send(op, *, kv_layout=None):
        client.frame = client._encode_request(op, kv_layout)

    client.request = send

    def run():
        client.kv_put("app/123", value)
        return client.frame

    return run


def measure(n):
    value = hashlib.shake_256(b"payload").digest(n)
    arms = {sdk.__name__: encoder(sdk, value) for sdk in (A, B)}
    reference = arms["A"]()
    times = {"A": [], "B": []}
    peaks = {}
    for name, run in arms.items():
        for _ in range(50):
            if run() != reference:
                raise ValueError("frame mismatch")
        tracemalloc.start()
        run()
        peaks[name] = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    count = max(100, min(10000, 8000000 // n))
    for arm in "ABBA" * 5:
        run = arms[arm]
        start = time.process_time_ns()
        for _ in range(count):
            run()
        times[arm].append((time.process_time_ns() - start) / count / 1000)
        if run() != reference:
            raise ValueError("frame mismatch")
    return dict(size=n, peak=peaks, us=times, count=count,
                medians={k: statistics.median(v) for k, v in times.items()},
                hash=hashlib.sha256(reference).hexdigest())


if __name__ == "__main__":
    sizes = (64, 511, 512, 1024, 4096, 16384, 65536, 65537, 130000)
    print(json.dumps(dict(
        python=platform.python_version(), arch=platform.machine(),
        sdk={m.__name__: hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
             for m in (A, B)},
        results=[measure(n) for n in sizes]), indent=2))
