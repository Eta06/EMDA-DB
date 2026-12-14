"""Measure small PUT variance with a third session duplicating one SDK."""
from contextlib import ExitStack, contextmanager
import argparse
import hashlib
from itertools import permutations
import json
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import time

import upgrade_drill as drill
from trial import participant


ORDERS = tuple("".join(p) for p in permutations("ABC"))


@contextmanager
def trial_root():
    root = Path(tempfile.mkdtemp(prefix="emda-put-control-"))
    try:
        yield root
    except BaseException:
        print("Private trial retained for local review:", root, file=sys.stderr)
        raise
    else:
        shutil.rmtree(root)


def save_failure(root, server, trial, binary, hashes, phase, name, previous, start, error):
    # Capture timing before any file I/O. Report exception types only, since
    # exception text can include a frame or local credential paths.
    end = time.monotonic_ns()
    cause = error.__cause__
    report = dict(trial=trial, binary=binary, sdk=hashes, phase=phase, key=name,
                  error=type(error).__name__, cause=type(cause).__name__ if cause else None,
                  errno=getattr(cause, "errno", None), server_exit=server.poll(),
                  gap_ns=start - previous, elapsed_ns=end - start)
    (root / "failure.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), file=sys.stderr)


def run(trial):
    duplicate = "AB"[trial % 2]
    order = ORDERS[trial]
    versions = {arm: duplicate if arm == "C" else arm for arm in order}
    hashes = {k: hashlib.sha256((Path(__file__).parent / v / "sdk/python/emda_db.py")
                                .read_bytes()).hexdigest() for k, v in versions.items()}
    builds = {k: participant(Path(__file__).parent / v, k) for k, v in versions.items()}
    binary, _, sha = builds["A"]
    if any(b[2] != sha for b in builds.values()):
        raise ValueError("expected one server build")
    with trial_root() as root:
        ca, key = drill.generate_self_signed_tls(root / "tls", [])
        tokens = {p: secrets.token_hex(32) for p in ("ordinary", "economy")}
        projects = [drill.build_project_spec(p, token, data_log_bytes=128 << 20,
                    economy_bytes=256 << 20 if p == "economy" else None)
                    for p, token in tokens.items()]
        for project in projects:
            project["max_live_keys_per_store"] = 8192
        config = drill.write_server_config(root / "config.json",
            data_root=drill.make_private_dir(root / "data"), tls_cert=ca, tls_key=key,
            projects=projects)
        rows = []
        for verify in (False, True):
            with ExitStack() as stack:
                server, port = drill.start_server(stack, binary, config, "paired", [])
                profiles = ("ordinary", "economy")
                for profile in reversed(profiles) if trial % 2 else profiles:
                    token = tokens[profile]
                    sessions = {}
                    last = {}
                    for arm, (_, sdk, _) in builds.items():
                        client = drill.make_client(sdk, port=port, project=profile,
                                                   token=token, ca_file=ca)
                        sessions[arm] = stack.enter_context(client.open_session())
                        last[arm] = time.monotonic_ns()
                    for size in ((64, 1024) if trial % 2 == 0 else (1024, 64)):
                        for i in range(-18, 600):
                            for arm in ORDERS[(i + trial) % 6]:
                                name = f"{profile}/{size}/{i}/{arm}"
                                value = hashlib.shake_256(name.encode()).digest(size)
                                session = sessions[arm]
                                start = time.monotonic_ns()
                                try:
                                    if verify:
                                        if session.kv_get(name) != value:
                                            raise ValueError(name)
                                        last[arm] = time.monotonic_ns()
                                        continue
                                    cpu = time.process_time_ns()
                                    session.kv_put(name, value)
                                    elapsed = time.process_time_ns() - cpu
                                except Exception as error:
                                    save_failure(root, server, trial, sha, hashes,
                                                 "read" if verify else "write", name,
                                                 last[arm], start, error)
                                    raise
                                last[arm] = time.monotonic_ns()
                                wall = last[arm] - start
                                if i >= 0:
                                    rows.append([profile, size, i, arm, elapsed, wall])
        print(json.dumps(dict(trial=trial, binary=sha, sdk=hashes, rows=rows)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--trial", type=int, choices=range(6))
    args = parser.parse_args()
    for trial in range(6) if args.trial is None else (args.trial,):
        run(trial)
