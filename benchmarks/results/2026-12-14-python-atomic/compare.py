"""Paired Python grouped insert timings, one fresh deployment per arm."""
from hashlib import sha256, shake_256
import importlib.util
import json
from pathlib import Path
import ssl
import sys
import tempfile
from time import process_time_ns

from scripts.benchmarks import kv_atomic_tls as lab


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def encoding(sdk, rows):
    c = object.__new__(sdk.Client)
    c._project, c._credential, c._token = "app", "admin", "ab" * 32
    start = process_time_ns()
    for _ in range(500):
        frame = c._encode_request(sdk._kv_put_many_operation(rows), None)
    return (process_time_ns() - start) / 500000, sha256(frame).hexdigest()


def main():
    binary, old, new = [Path(x).resolve(strict=True) for x in sys.argv[1:]]
    sdks = dict(A=load("baseline", old), B=load("candidate", new))
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        lab.drill.generate_self_signed_tls(base / "tls", [])
        for size in (4096, 64):
            rows = [(f"k{i:07}", shake_256(i.to_bytes(8, "big")).digest(size)) for i in range(2048)]
            for i in range(8):
                for profile in (("ordinary", "economy") if i % 2 == 0 else ("economy", "ordinary")):
                    frames = set()
                    for arm in ("AB" if i % 4 in (0, 3) else "BA"):
                        sdk = sdks[arm]
                        cpu, frame = encoding(sdk, rows[:16])
                        frames.add(frame)
                        root = lab.drill.make_private_dir(base / str(len(results)))
                        start = process_time_ns()
                        data = lab.trial(binary, sdk, profile, rows, 16, base / "tls/cert.pem", root)
                        results.append(dict(pair=i, arm=arm, frame=frame, encoding_us=cpu,
                                            driver_ms=(process_time_ns()-start)/1e6, **data))
                        print(size, i, profile, arm, data["keys_s"], file=sys.stderr)
                    if len(frames) != 1:
                        raise RuntimeError("wire mismatch")
    print(json.dumps(dict(server=digest(binary), A=digest(old), B=digest(new),
                          python=sys.version, tls=ssl.OPENSSL_VERSION, results=results), indent=2))


if __name__ == "__main__":
    main()
