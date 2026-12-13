"""Compare transient Python allocations for one encode with prebuilt inputs."""
import gc
import json
import sys
import tracemalloc
from compare import load, digest
from pathlib import Path

for size in (64, 4096):
    for stem in ("key", "🐈"):
        for kind in (bytes, bytearray):
            rows = [(f"{stem}{i}", kind(size)) for i in range(16)]
            for arm, path in zip("AB", sys.argv[1:], strict=True):
                sdk = load(arm, path)
                c = object.__new__(sdk.Client)
                c._project, c._credential, c._token = "app", "admin", "ab" * 32

                def encode():
                    return c._encode_request(sdk._kv_put_many_operation(rows), None)

                frame = encode()
                gc.collect()
                tracemalloc.start()
                actual = encode()
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                if actual != frame or arm == "B" and actual != original:
                    raise ValueError("frame mismatch")
                original = actual
                print(json.dumps(dict(size=size, stem=stem, kind=kind.__name__, arm=arm,
                                      peak=peak, length=len(frame), sdk=digest(Path(path)))))
