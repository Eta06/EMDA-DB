"""Run from the repository root with PYTHONPATH=."""
import hashlib
import json
from contextlib import ExitStack
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

from scripts import upgrade_drill as drill


def trial(binary, client, sdk, profile, width, size, count, ca, root):
    token = secrets.token_hex(32)
    spec = drill.build_project_spec(
        profile, token, data_log_bytes=16 << 20,
        economy_bytes=64 << 20 if profile == "economy" else None,
    )
    total = (count + 1) * width
    spec["max_live_keys_per_store"] = total + 64
    config = drill.write_server_config(
        root / "config.json", data_root=drill.make_private_dir(root / "data"),
        tls_cert=ca, tls_key=ca.parent / "key.pem", projects=[spec],
    )
    with ExitStack() as stack:
        _, port = drill.start_server(stack, binary, config, "write", [])
        params = dict(profile=profile, width=width, size=size, count=count,
                      token=token, ca=str(ca), port=port)
        times = json.loads(subprocess.check_output(
            [client], input=json.dumps(params), text=True, timeout=60))
        if len(times) != count or any(type(t) is not int or t <= 0 for t in times):
            raise ValueError("invalid sample")
    with ExitStack() as stack:
        _, port = drill.start_server(stack, binary, config, "read", [])
        reader = drill.make_client(sdk, port=port, project=profile, token=token, ca_file=ca)
        session = stack.enter_context(reader.open_session())
        for i in range(0, total, width):
            ids = range(i, i + width)
            expected = [n.to_bytes(4, "big") + bytes([n % 251]) * (size - 4) for n in ids]
            if session.kv_get_many([f"k/{n:05}" for n in ids]) != expected:
                raise ValueError(f"{profile} mismatch at {i}")
    return dict(profile=profile, width=width, size=size, verified=total, ns=times)


def main():
    binary, work = (Path(s).resolve(strict=True) for s in sys.argv[1:])
    sdk = drill.load_sdk(Path.cwd())
    clients = {rev: work / f"{rev}-client" for rev in ("555dec1e", "697c0693")}
    hashes = {name: hashlib.sha256(path.read_bytes()).hexdigest()
              for name, path in dict(server=binary, **clients).items()}
    if len(set(hashes.values())) != 3:
        raise ValueError("expected distinct builds")
    print(json.dumps(hashes), flush=True)
    a, b = clients
    with tempfile.TemporaryDirectory() as tmp:
        ca, _ = drill.generate_self_signed_tls(Path(tmp) / "tls", [])
        for index, rev in enumerate([a, b, b, a] * 2):
            profiles = ["ordinary", "economy"]
            for profile in profiles[::-1] if index % 2 else profiles:
                for width, size in [(1, 64), (1, 65536), (64, 1024)]:
                    with tempfile.TemporaryDirectory() as folder:
                        row = trial(binary, clients[rev], sdk, profile, width,
                                    size, 128, ca, Path(folder).resolve())
                        print(json.dumps(dict(index=index, rev=rev, **row)), flush=True)


if __name__ == "__main__":
    main()
