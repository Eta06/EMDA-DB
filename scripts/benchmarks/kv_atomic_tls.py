"""Compare one durable ACK per key with one per explicit group over loopback TLS."""
import argparse
from contextlib import ExitStack
import hashlib
from itertools import permutations
import json
from pathlib import Path
import platform
import secrets
import ssl
import tempfile
from time import perf_counter_ns

from scripts import upgrade_drill as drill


def trial(binary, sdk, profile, rows, width, ca, root):
    token = secrets.token_hex(32)
    spec = drill.build_project_spec(profile, token, data_log_bytes=16 << 20,
                                    economy_bytes=32 << 20 if profile == "economy" else None)
    spec["max_live_keys_per_store"] = len(rows) + 64
    config = drill.write_server_config(root / "config.json", data_root=drill.make_private_dir(root / "data"),
                                       tls_cert=ca, tls_key=ca.parent / "key.pem", projects=[spec])

    def connect(stack):
        _, port = drill.start_server(stack, binary, config, "atomic", [])
        client = drill.make_client(sdk, port=port, project=profile, token=token, ca_file=ca)
        return stack.enter_context(client.open_session())

    chunks = [rows[i:i + width] for i in range(0, len(rows), width)]
    samples = []
    with ExitStack() as stack:
        session = connect(stack)
        session.kv_put("warm", b"warm")
        start = perf_counter_ns()
        for chunk in chunks:
            before = perf_counter_ns()
            if width == 1:
                session.kv_put(*chunk[0])
            else:
                session.kv_put_many(chunk)
            samples.append(perf_counter_ns() - before)
        elapsed = perf_counter_ns() - start
    with ExitStack() as stack:
        session = connect(stack)
        for i in range(0, len(rows), 16):
            keys, values = zip(*rows[i:i + 16])
            if session.kv_get_many(list(keys)) != list(values):
                raise ValueError(f"reopen mismatch at {profile} group {i}")
    samples.sort()
    return dict(profile=profile, width=width, bytes_per_value=len(rows[0][1]), verified=len(rows),
                requests=len(samples), wall_ns=elapsed, keys_s=round(len(rows) * 1e9 / elapsed, 1),
                request_p50_us=samples[(len(samples)-1)//2] / 1000, request_max_us=samples[-1] / 1000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--keys", type=int, default=1024)
    args = parser.parse_args()
    if not 16 <= args.keys <= 2048 or args.keys % 16:
        parser.error("use a multiple of 16 between 16 and 2048")
    binary = args.server.resolve(strict=True)
    sdk = drill.load_sdk(Path(__file__).resolve().parents[2])
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        drill.generate_self_signed_tls(base / "tls", [])
        for size in (64, 4096):
            rows = [(f"k{i:07}", hashlib.shake_256(i.to_bytes(8, "big")).digest(size))
                    for i in range(args.keys)]
            for n, widths in enumerate(permutations((1, 4, 16))):
                profiles = ["ordinary", "economy"]
                for profile in profiles[::-1] if n % 2 else profiles:
                    for width in widths:
                        root = drill.make_private_dir(base / str(len(results)))
                        results.append(dict(round=n, **trial(binary, sdk, profile, rows, width,
                                                             base / "tls/cert.pem", root)))
    print(json.dumps(dict(server_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                          sdk_sha256=hashlib.sha256(Path(sdk.__file__).read_bytes()).hexdigest(),
                          python=platform.python_version(), tls=ssl.OPENSSL_VERSION, results=results), indent=2))


if __name__ == "__main__":
    main()
