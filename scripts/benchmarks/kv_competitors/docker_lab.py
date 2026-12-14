"""Linux lab for disposable, loopback-only KV comparisons. Run as a script."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time

PY = "python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d"
DEB = "debian@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e"
EMDA_RUNTIMES = {"debian": DEB, "python": PY}
REDIS = "redis@sha256:56a1737794e36c3ebe8a4544a8ab421af3ab1a6488fb2238aec228c404933fed"
PG = "postgres@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328"
MONGO = "mongo@sha256:a41c17abd625b1417858c7c316906cf295f219a8d2fa19340b96be04b3233908"
ROOT = Path(__file__).resolve().parents[3]
ENGINES = ("ordinary", "economy", "redis", "postgres", "mongodb", "sqlite")
READY = """import socket,time,sys
for _ in range(150):
    try:
        socket.create_connection(('127.0.0.1',int(sys.argv[1])),1).close()
        break
    except OSError:
        time.sleep(.1)
else: raise RuntimeError('server did not start')"""
FIRST_QUERY = """import sys
from scripts.benchmarks.kv_competitors.cli import _build_adapter, build_parser
args = build_parser().parse_args(sys.argv[1:])
adapter = _build_adapter(args)
if args.engine == 'emda':
    adapter._build_client().project_status()
elif args.engine == 'redis':
    client = adapter._connect()
    try:
        if not client.ping():
            raise RuntimeError('Redis PING failed')
    finally:
        client.close()
elif args.engine == 'postgres':
    client = adapter._connect()
    try:
        client.execute('SELECT 1').fetchone()
    finally:
        client.close()
else:
    client = adapter._connect()
    try:
        client.admin.command('ping')
    finally:
        client.close()
"""


def disk_scratch():
    """Reject memory-backed database files in no-swap server trials."""
    parent = tempfile.gettempdir()
    kind = subprocess.check_output(["stat", "-f", "-c", "%T", parent], text=True).strip()
    if kind in ("tmpfs", "ramfs"):
        raise RuntimeError(f"{parent} uses {kind}. Set TMPDIR to a private disk-backed directory.")
    return tempfile.TemporaryDirectory(dir=parent)


def docker(*args, **kw):
    return subprocess.check_output(["docker", *args], text=True, **kw).strip()


def group_path(cid):
    pid = int(docker("inspect", "-f", "{{.State.Pid}}", cid))
    group = Path(f"/proc/{pid}/cgroup").read_text().strip().split("0::/")[1]
    return Path("/sys/fs/cgroup") / group


def read_group(cid, names):
    path = group_path(cid)
    return {name: (path / name).read_text().strip() for name in names}


def sample(cid):
    return read_group(cid, ("cpu.stat", "memory.peak", "memory.stat", "memory.events", "io.stat"))


def resource_sample(cid):
    snapshot = read_group(cid, ("cpu.stat", "memory.current", "memory.events"))
    check_oom("startup/idle worker", snapshot)
    return snapshot


def wait_ready(cid, port):
    docker("run", "--rm", "--network", f"container:{cid}", PY, "python", "-c", READY, str(port))


def check_oom(role, snapshot):
    events = dict(line.split() for line in snapshot["memory.events"].splitlines())
    if int(events["oom"]) or int(events["oom_kill"]):
        raise RuntimeError(f"{role} reported OOM events: {events}")


def usage_usec(snapshot):
    return int(dict(line.split() for line in snapshot["cpu.stat"].splitlines())["usage_usec"])


def startup_idle(args, name, limits, server, client, flags, env, port, folder):
    result = dict(status="ok", requested_samples=args.resource_samples,
                  requested_idle_seconds=args.idle_seconds, samples=[])
    if name == "sqlite":
        result.update(status="not_applicable",
                      reason="embedded SQLite has no standalone server process or idle service")
        return result
    result["initial_storage"] = "fresh"
    for index in range(args.resource_samples):
        # Other services get fresh Docker storage from each create. Mask
        # EMDA's workload directory while retaining the same TLS identity.
        fresh = None
        mounts = []
        if name in ("ordinary", "economy"):
            fresh = folder / f"startup-{index}"
            fresh.mkdir(mode=0o700)
            mounts = ["-v", f"{fresh}:/lab/projects"]
        cid = docker("create", "--network=none", *limits, *mounts, *server)
        try:
            started = time.monotonic_ns()
            docker("start", cid)
            wait_ready(cid, port)
            ready = time.monotonic_ns()
            docker("run", *client, "--network", f"container:{cid}", PY, "python", "-c", FIRST_QUERY,
                   "run", "--engine", "emda" if name in ("ordinary", "economy") else name,
                   "--disposable-target", *flags, env=env)
            queried = time.monotonic_ns()
            idle_started = time.monotonic_ns()
            before = resource_sample(cid)
            time.sleep(args.idle_seconds)
            after = resource_sample(cid)
            idle_finished = time.monotonic_ns()
            if fresh is not None and not (fresh / "kvbench-disposable-test/data/records.log").is_file():
                raise RuntimeError(f"{name} startup did not initialize fresh storage")
            cpu_delta = usage_usec(after) - usage_usec(before)
            if cpu_delta < 0:
                raise RuntimeError(f"{name} cgroup CPU usage decreased during idle sampling")
            result["samples"].append(dict(
                process_ready_ns=ready - started,
                first_query_ns=queried - started,
                idle=dict(duration_ns=idle_finished - idle_started,
                          cpu_usage_delta_usec=cpu_delta,
                          memory_current_before_bytes=int(before["memory.current"]),
                          memory_current_after_bytes=int(after["memory.current"]))))
        finally:
            docker("rm", "-fv", cid)
    return result


def project_caps(name, large_fixture):
    caps = dict(max_in_flight=32, sql_log_bytes=1 << 20,
                max_live_keys_per_store=1_000_000 if large_fixture else 100_000,
                data_log_bytes=1 << 30 if large_fixture else 128 << 20)
    if name == "economy":
        caps["economy_data_bytes"] = 3 << 30 if large_fixture else 256 << 20
    elif large_fixture:
        caps["max_live_key_bytes_per_store"] = 16 << 20
    return caps


def check_runtime(binary, runtime, limits):
    image = EMDA_RUNTIMES[runtime]
    if not binary.is_file():
        raise ValueError("expected an EMDA server binary")
    try:
        version = docker("run", "--rm", "--network=none", *limits, "-v", f"{binary}:/server:ro",
                         image, "/server", "--version")
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f"EMDA --version failed in {image}. Check binary and runtime compatibility.") from error
    if not re.fullmatch(r"emda-server [0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?", version):
        raise RuntimeError(f"Unexpected EMDA --version output in {image}")
    return dict(server_runtime=runtime, server_runtime_image=image, server_version=version)


def setup_emda(folder, name, binary, large_fixture=False, *, runtime="debian"):
    subprocess.run(["openssl", "req", "-newkey", "rsa:2048", "-x509", "-nodes",
                    "-days", "1", "-subj", "/CN=localhost", "-addext",
                    "subjectAltName=DNS:localhost", "-addext", "basicConstraints=critical,CA:FALSE",
                    "-keyout", folder / "key", "-out", folder / "cert"], check=True,
                   stderr=subprocess.DEVNULL)
    token = secrets.token_hex(32)
    (folder / "projects").mkdir(mode=0o700)
    project = dict(id="kvbench-disposable-test", **project_caps(name, large_fixture),
                   credentials=[dict(id="owner", role="admin",
                   expires_unix_seconds=4102444800,
                   token_sha256=hashlib.sha256(bytes.fromhex(token)).hexdigest())])
    (folder / "config").write_text(json.dumps(dict(bind="127.0.0.1:7443",
        data_root="/lab/projects", tls_cert="/lab/cert", tls_key="/lab/key",
        max_connections=64, max_concurrent_wakes=4, max_queued_wakes=8,
        timeout_ms=15000, projects=[project])))
    server = ["-v", f"{binary}:/server:ro", "-v", f"{folder}:/lab"]
    if name == "economy":
        server += ["-e", "MALLOC_ARENA_MAX=2"]
    server += [EMDA_RUNTIMES[runtime], "/server", "/lab/config"]
    return server, token


def run(args, name, folder):
    # SQLite shares one process with its client. Give it the combined
    # allowance of both containers in the equal-total comparison.
    scale = 2 if args.equal_total and name == "sqlite" else 1
    limits = [f"--cpus={2 * scale}", f"--memory={512 * scale}m",
              f"--memory-swap={512 * scale}m"]
    prefix = ["--key-prefix", "kvbench_disposable_trial:"]
    server, token, flags, port = [], None, [], None
    engine = name
    if name in ("ordinary", "economy"):
        engine = "emda"
        runtime = check_runtime(args.binary, args.emda_runtime, limits)
        server, token = setup_emda(folder, name, args.binary, args.large_fixture, runtime=args.emda_runtime)
        flags = [*prefix, "--project", "kvbench-disposable-test", "--credential", "owner",
                 "--server-name", "localhost", "--ca-file", "/ca", "--token-env", "BENCH_TOKEN"]
        port = 7443
    elif name == "redis":
        server = [REDIS, "redis-server", "--appendonly", "yes", "--appendfsync", "always",
                  "--save", "", "--bind", "127.0.0.1"]
        flags, port = prefix, 6379
    elif name == "postgres":
        server = ["-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_DB=bench", PG,
                  "postgres", "-c", "listen_addresses=127.0.0.1"]
        flags, port = ["--database", "bench", "--user", "postgres",
                       "--table", "kvbench_disposable_trial"], 5432
    elif name == "mongodb":
        server = [MONGO, "mongod", "--bind_ip", "127.0.0.1", "--wiredTigerCacheSizeGB", "0.25"]
        flags, port = ["--database", "kvbench_disposable_trial", "--collection",
                       "kvbench_disposable_data"], 27017
    else:
        flags = ["--db-dir", "/kvbench_disposable_trial"]
    client = ["--rm", *limits, "-v", f"{ROOT}/scripts/benchmarks/kv_competitors:/b/scripts/benchmarks/kv_competitors:ro",
              "-v", f"{ROOT}/sdk/python:/b/sdk/python:ro", "-v", f"{args.drivers}:/clients:ro",
              "-w", "/b", "-e", "PYTHONPATH=/clients", "-e", "PYTHONDONTWRITEBYTECODE=1"]
    env = os.environ.copy()
    if token:
        client += ["-e", "BENCH_TOKEN", "-v", f"{folder}/cert:/ca:ro"]
        env["BENCH_TOKEN"] = token
    resource_client = list(client)
    if args.atomic_width:
        client += ["-e", f"ATOMIC_WIDTH={args.atomic_width}"]
    report = dict(name=name, clients=args.clients, client_image=PY, load=os.getloadavg(),
                  budget="equal-total" if args.equal_total else "per-container",
                  container_limits=limits)
    cid = None
    try:
        if server:
            # Keep the ID for volume cleanup even when startup fails.
            cid = docker("create", "--network=none", *limits, *server)
            docker("start", cid)
            report["server_image"] = docker("inspect", "-f", "{{.Image}}", cid)
            client += ["--network", f"container:{cid}"]
            flags += ["--host", "127.0.0.1", "--port", str(port)]
            wait_ready(cid, port)
            if args.atomic_width:
                # Expose only this disposable worker's CPU counters to the driver.
                client += ["--mount", f"type=bind,src={group_path(cid)}/cpu.stat,dst=/worker-cpu.stat,readonly"]
            report["before"] = sample(cid)
            check_oom("worker", report["before"])
        else:
            client += ["--network=none",
                       "-v", f"{folder}:/kvbench_disposable_trial"]
        result = docker("run", *client, PY, "python", "-c", """
from pathlib import Path
import contextlib, io, json, os
if "ATOMIC_WIDTH" in os.environ:
    from scripts.benchmarks.kv_competitors.atomic import main
else:
    from scripts.benchmarks.kv_competitors.cli import main
def read_group():
    return {n: (Path("/sys/fs/cgroup") / n).read_text().strip() for n in
            ("cpu.stat", "memory.peak", "memory.stat", "memory.events", "io.stat")}
before = read_group()
with contextlib.redirect_stdout(io.StringIO()) as buf:
    code = main()
if code:
    raise SystemExit(code)
print(json.dumps(dict(benchmark=json.loads(buf.getvalue()), client_before=before, client_after=read_group())))
""",
                        "run", "--engine", engine, "--disposable-target", "--keep-fixture",
                        "--clients", str(args.clients), "--rounds", str(args.rounds),
                        "--ops-per-client", str(args.ops), "--preload-keys-per-client", str(args.preload),
                        *(["--preload-timeout-seconds", "1200"] if args.large_fixture else []),
                        *(["--hot-set"] if args.hot_set else []),
                        "--value-bytes", str(args.value_bytes), *flags, env=env)
        report.update(json.loads(result))
        if cid:
            report["after"] = sample(cid)
            check_oom("worker", report["after"])
        check_oom("client", report["client_after"])
        if token:
            report.update(runtime)
            report["project_caps"] = project_caps(name, args.large_fixture)
            report["sha256"] = hashlib.sha256(args.binary.read_bytes()).hexdigest()
    finally:
        if cid:
            docker("rm", "-fv", cid)
    if args.resource_samples:
        report["startup_idle"] = startup_idle(args, name, limits, server, resource_client, flags, env, port, folder)
    return report


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=ENGINES)
    parser.add_argument("--drivers", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--emda-runtime", choices=EMDA_RUNTIMES, default="debian",
                        help="pinned EMDA server image (python for newer glibc)")
    parser.add_argument("--equal-total", action="store_true",
                        help="give embedded SQLite the combined CPU and memory of a server and driver")
    parser.add_argument("--clients", type=int, default=1)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--ops", type=int, default=200)
    parser.add_argument("--preload", type=int, default=50)
    parser.add_argument("--value-bytes", type=int, default=64)
    parser.add_argument("--atomic-width", type=int, choices=(1, 4, 16, 64),
                        help="single-client atomic inserts. --ops counts keys, excluding warmup")
    parser.add_argument("--hot-set", action="store_true")
    parser.add_argument("--large-fixture", action="store_true",
                        help="raise EMDA project storage and key caps for large fixtures")
    parser.add_argument("--resource-samples", type=int, default=0,
                        help="repeat post-benchmark startup and idle sampling (default 0: disabled)")
    parser.add_argument("--idle-seconds", type=float, default=10.0,
                        help="requested idle window per resource sample (default 10)")
    opts = parser.parse_args(argv)
    if not 1 <= opts.value_bytes <= 65536:
        parser.error("--value-bytes must be between 1 and 65536")
    if opts.resource_samples < 0:
        parser.error("--resource-samples must be at least 0")
    if not math.isfinite(opts.idle_seconds) or opts.idle_seconds <= 0:
        parser.error("--idle-seconds must be greater than 0")
    if opts.atomic_width and (
        opts.engine == "mongodb" or opts.clients != 1 or opts.rounds != 1 or opts.hot_set
        or opts.large_fixture or opts.preload != 0 or not 1 <= opts.ops <= 4096
        or opts.ops % opts.atomic_width or opts.value_bytes > 4096
    ):
        parser.error("atomic mode needs --preload 0, one client and round, 1..4096 keys divisible "
                     "by width, values <=4096 B, no hot set, large fixture or standalone MongoDB")
    # With the fixed lab keys and credentials, 64 entries use 4,158
    # bytes of JSON before the two hex digits per payload byte.
    if opts.engine in ("ordinary", "economy") and opts.atomic_width == 64 and opts.value_bytes > 2015:
        parser.error("64 EMDA entries exceed the 256 KiB frame above 2015 bytes/value. "
                     "Use --atomic-width 16 or reduce --value-bytes.")
    opts.binary = opts.binary.resolve(strict=True)
    opts.drivers = opts.drivers.resolve(strict=True)
    return opts


if __name__ == "__main__":
    opts = parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        print(json.dumps(run(opts, opts.engine, Path(temp)), indent=2))
