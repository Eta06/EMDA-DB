"""Mixed TLS A/B of EMDA_PROBE_GROUP_GATHER (0 = control, 1 = gather), one binary.

Each trial has a fresh project and three server lifetimes:
  seed     untimed puts of the keys that will be overwritten and deleted (arm 0)
  load     40% GET, 20% insert, 20% overwrite, 20% delete, one TLS session per process
  restart  every key is read back and the complete key listing is compared
Each lane owns its keys, so every GET during load has one exact answer. No retries.
Patterns: steady = closed loop. burst = all lanes start together, run --burst
operations each, then pause. depart = lanes finish after unequal shares of the work
(1:2:...:n) and close their sessions, ending with a lone writer.
"""
import argparse
import hashlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import queue
import random
import secrets
import signal
import statistics
import subprocess
import sys
import tempfile
import time

# Same image digests as gather_ab.py.
PY = "python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d"
DEB = "debian@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e"
BLOCK = ["get"] * 4 + ["insert", "overwrite", "delete"] * 2
KINDS = ("get", "insert", "overwrite", "delete")
CGROUP_FILES = ("cpu.stat", "memory.current", "memory.peak", "memory.stat", "memory.events")
PROC, CGROUP = Path("/proc"), Path("/sys/fs/cgroup")
MOUNT = "/server-cgroup"  # the server's counters, read-only inside the client container


# ---- workload --------------------------------------------------------------
def lane_ops(total, clients, pattern):
    """Operations per lane, in whole blocks so that the mix is exact."""
    weights = range(1, clients + 1) if pattern == "depart" else [1] * clients
    return [max(round(total * w / sum(weights) / len(BLOCK)), 1) * len(BLOCK) for w in weights]


def value(tag, size):
    return (hashlib.sha256(tag.encode()).digest() * (size // 32 + 1))[:size]


def seeds(lane, spec):
    """Keys stored before the load: an overwrite pool and one key per delete."""
    names = [f"o/{i:06}" for i in range(spec["pool"])]
    names += [f"d/{i:06}" for i in range(spec["ops"][lane] // 5)]
    return {f"{lane:03}/{n}": value(f"seed/{lane}/{n}", spec["value_bytes"]) for n in names}


def plan(lane, spec):
    """Returns [(kind, key, value)] and the final key state. For GET, value is the answer."""
    rng, state, jobs = random.Random(f"{spec['seed']}/{lane}"), dict(seeds(lane, spec)), []
    done = dict(insert=0, overwrite=0, delete=0)
    for _ in range(spec["ops"][lane] // len(BLOCK)):
        for kind in rng.sample(BLOCK, len(BLOCK)):
            if kind == "get":  # the next insert (absent) and next delete (live) are eligible too
                group = rng.choice(("o", "o", "i", "d"))
                count = dict(o=spec["pool"], i=done["insert"] + 1, d=done["delete"] + 1)[group]
                # Half of the insert and delete reads look at the most recent ones.
                low = max(count - 4, 0) if group != "o" and rng.random() < .5 else 0
                key = f"{lane:03}/{group}/{rng.randrange(low, count):06}"
                jobs.append((kind, key, state.get(key)))
                continue
            index = rng.randrange(spec["pool"]) if kind == "overwrite" else done[kind]
            done[kind] += 1
            key = f"{lane:03}/{kind[0]}/{index:06}"
            if (key in state) == (kind == "insert"):
                raise AssertionError(f"plan: {kind} of {key}")
            new = None if kind == "delete" else value(f"{lane}/{len(jobs)}", spec["value_bytes"])
            jobs.append((kind, key, new))
            state[key] = new
    return jobs, state


# ---- client side -----------------------------------------------------------
def connect(spec):
    sys.path.insert(0, spec["sdk"])
    from emda_db import Client
    return Client(host="127.0.0.1", port=spec["port"], server_name="localhost", project="gather",
                  credential="owner", ca_file=spec["ca"], token=os.environ["BENCH_TOKEN"],
                  timeout=15).open_session()


def cgroup_snapshot(folder):
    """Flat counters; memory.stat is reduced to the interesting gauges."""
    out = {}
    for name in CGROUP_FILES:
        if not (folder / name).exists():
            continue
        text = (folder / name).read_text()
        if name.endswith(("current", "peak")):
            out[name] = int(text)
        else:
            rows = {k: int(v) for k, v in (line.split() for line in text.splitlines())}
            out[name] = {k: rows[k] for k in ("anon", "file", "kernel", "slab") if k in rows} \
                if name == "memory.stat" else rows
    return out


def run_jobs(session, jobs, times):
    for kind, key, data in jobs:
        t = time.monotonic_ns()
        if kind == "get":
            got = session.kv_get(key)
        elif data is None:
            session.kv_delete(key)
        else:
            session.kv_put(key, data)
        times[kind].append(time.monotonic_ns() - t)
        if kind == "get" and got != data:
            raise RuntimeError(f"MISMATCH during load: {key}")


def lane_main(lane, spec, gate, out):
    try:
        jobs, _ = plan(lane, spec)
        size = spec["burst"] if spec["pattern"] == "burst" else len(jobs)
        times, spans = {k: [] for k in KINDS}, []
        with connect(spec) as session:
            session.kv_get("warm")
            for at in range(0, len(jobs), size):
                if at:
                    time.sleep(spec["gap_ms"] / 1000)
                gate.wait()
                if not at:
                    before = cgroup_snapshot(Path(spec["cgroup"])) if spec["cgroup"] else {}
                start = time.monotonic_ns()
                run_jobs(session, jobs[at:at + size], times)
                spans.append((start, time.monotonic_ns()))
            after = cgroup_snapshot(Path(spec["cgroup"])) if spec["cgroup"] else {}
        out.put((spans, times, before, after))
    except BaseException:
        gate.abort()
        raise


def latency(samples):
    samples = sorted(samples)
    pick = lambda q: samples[math.ceil(q * len(samples)) - 1] / 1000
    return dict(n=len(samples), p50_us=pick(.5), p95_us=pick(.95), p99_us=pick(.99), max_us=samples[-1] / 1000)


def resources(rows, ops):
    """CPU and throttling from the first operation to the last, and memory at the end."""
    first = min((r[2] for r in rows), key=lambda s: s["cpu.stat"]["usage_usec"])
    last = max((r[3] for r in rows), key=lambda s: s["cpu.stat"]["usage_usec"])
    cpu = {k: last["cpu.stat"][k] - first["cpu.stat"].get(k, 0) for k in
           ("usage_usec", "user_usec", "system_usec", "nr_periods", "nr_throttled", "throttled_usec")
           if k in last["cpu.stat"]}
    return dict(cpu=cpu, cpu_us_per_op=cpu["usage_usec"] / ops, memory_start=first["memory.current"],
                memory_end=last["memory.current"], memory_stat_end=last["memory.stat"])


def summarize(rows, spec):
    merged = {k: [t for r in rows for t in r[1][k]] for k in KINDS}
    writes = [t for k in KINDS[1:] for t in merged[k]]
    n = len(writes) + len(merged["get"])
    # Lanes start every burst together, so paused time is outside these spans.
    spans = [(min(s for s, _ in group), max(e for _, e in group)) for group in zip(*(r[0] for r in rows))]
    active = sum(end - start for start, end in spans)
    return dict(ops=n, writes=len(writes), reads_verified=len(merged["get"]), ops_per_sec=n * 1e9 / active,
                active_s=active / 1e9, wall_s=(spans[-1][1] - spans[0][0]) / 1e9,
                latency=dict({k: latency(v) for k, v in merged.items()}, write=latency(writes)),
                resources=resources(rows, n) if spec["cgroup"] else None)


def load(spec):
    with connect(spec) as session:  # wake the project first: racing its opening is answered busy
        session.kv_get("warm")
    ctx = mp.get_context("spawn")
    lanes = len(spec["ops"])
    gate, out = ctx.Barrier(lanes, timeout=120), ctx.Queue()
    procs = [ctx.Process(target=lane_main, args=(i, spec, gate, out), daemon=True) for i in range(lanes)]
    for p in procs:
        p.start()
    rows = []
    while len(rows) < lanes:
        try:
            rows.append(out.get(timeout=1))
        except queue.Empty:
            if any(p.exitcode for p in procs):
                raise SystemExit("client failed")
    for p in procs:
        p.join(30)
        if p.exitcode != 0:
            raise SystemExit("client failed")
    return summarize(rows, spec)


def seed(spec):
    count = 0
    for lane in range(len(spec["ops"])):
        with connect(spec) as session:
            for key, data in seeds(lane, spec).items():
                session.kv_put(key, data)
                count += 1
    return dict(writes=count)


def restart(spec):
    live, absent = set(), 0
    for lane in range(len(spec["ops"])):
        _, state = plan(lane, spec)
        with connect(spec) as session:
            for key, data in state.items():
                if session.kv_get(key) != data:
                    raise SystemExit(f"MISMATCH after restart: {key}")
                absent += data is None
                if data is not None:
                    live.add(key)
    listed, after = [], None
    with connect(spec) as session:
        while True:
            page = session.kv_keys(after=after, limit=128)
            listed += page["keys"]
            after = page["next_after"]
            if after is None:
                break
    if len(listed) != len(live) or set(listed) != live:
        raise SystemExit("MISMATCH after restart: key listing")
    return dict(final_live=len(live), final_absent=absent)


# ---- host side -------------------------------------------------------------
def docker(*args, **kw):
    return subprocess.check_output(["docker", *args], text=True, **kw).strip()


def cgroup(cid):
    """The server's own cgroup v2 folder on this host."""
    pid = int(docker("inspect", "-f", "{{.State.Pid}}", cid))
    paths = [line[4:] for line in (PROC / str(pid) / "cgroup").read_text().splitlines() if line.startswith("0::/")]
    if len(paths) != 1 or not paths[0] or ".." in Path(paths[0]).parts:
        raise RuntimeError("expected a dedicated cgroup v2 server")
    group = CGROUP / paths[0]
    if (group / "cgroup.procs").read_text().split() != [str(pid)]:
        raise RuntimeError("server does not have a private cgroup")
    return group


def serve(opts, lab, arm, token, spec):
    """One server lifetime with one client. Returns client result, server counters, cgroup."""
    env = dict(os.environ, BENCH_TOKEN=token, EMDA_PROBE_GROUP_GATHER=str(arm))
    group = final = cid = None
    if opts.native:
        log = open(lab / "log", "w+")
        server = subprocess.Popen([opts.binary, lab / "config"], stdout=log, stderr=log, env=env)
        read = lambda: (lab / "log").read_text()
        alive = lambda: server.poll() is None
    else:
        cid = docker("run", "-d", "--pull=never", "--network=none", "--cpus=2", f"--memory={opts.memory}m",
                     f"--memory-swap={opts.memory}m", f"--user={os.getuid()}:{os.getgid()}",
                     "-e", "MALLOC_ARENA_MAX=2", "-e", f"EMDA_PROBE_GROUP_GATHER={arm}",
                     "-v", f"{opts.binary}:/server:ro", "-v", f"{lab}:{lab}", DEB, "/server", str(lab / "config"))
        read = lambda: docker("logs", cid, stderr=subprocess.STDOUT)
        alive = lambda: docker("inspect", "-f", "{{.State.Running}}", cid) == "true"
    try:
        until = time.monotonic() + 30
        while not (ready := [s for s in read().splitlines() if s.startswith("READY ")]):
            if time.monotonic() > until or not alive():
                raise RuntimeError("server did not start:\n" + read())
            time.sleep(.05)
        spec = dict(spec, port=int(ready[0].split()[1].rsplit(":", 1)[1]), ca=str(lab / "cert"),
                    sdk=str(opts.sdk) if opts.native else "/sdk", cgroup=None if opts.native else MOUNT)
        here = Path(__file__).resolve()
        if opts.native:
            command = [sys.executable, "-B", here, "client", json.dumps(spec)]
        else:
            group = cgroup(cid)
            mounts = [a for name in CGROUP_FILES if (group / name).exists()
                      for a in ("--mount", f"type=bind,source={group / name},target={MOUNT}/{name},readonly")]
            command = ["docker", "run", "--rm", "--pull=never", f"--network=container:{cid}", "--cpus=2",
                       "-e", "BENCH_TOKEN", "-v", f"{here}:/ab.py:ro", "-v", f"{opts.sdk}:/sdk:ro",
                       "-v", f"{lab / 'cert'}:{lab / 'cert'}:ro", *mounts, PY, "python", "-B", "/ab.py",
                       "client", json.dumps(spec)]
        result = json.loads(subprocess.check_output(command, text=True, env=env, timeout=1800))
        if group:
            final = cgroup_snapshot(group)
        # Ordinary stores are dropped only by the idle close, not on SIGTERM.
        until = time.monotonic() + 30
        while "GATHER_STATS " not in read():
            if time.monotonic() > until or not alive():
                raise RuntimeError("project was not closed when idle:\n" + read())
            time.sleep(.1)
        if opts.native:
            server.send_signal(signal.SIGTERM)
            code = server.wait(30)
        else:
            docker("stop", "-t", "30", cid)
            code, oom = docker("inspect", "-f", "{{.State.ExitCode}} {{.State.OOMKilled}}", cid).split()
            events = final["memory.events"]
            if oom != "false" or events.get("oom_kill", 0):
                raise RuntimeError(f"server ran out of memory: {events}")
            code = int(code)
        if code:
            raise RuntimeError(f"unclean exit {code}:\n" + read())
        stats = [line.split(" ", 1) for line in read().splitlines()
                 if line.startswith(("GATHER_STATS ", "ECONOMY_STATS "))]
        if sum(name == "GATHER_STATS" for name, _ in stats) != 1:
            raise RuntimeError("project was opened more than once:\n" + read())
        return result, {name: json.loads(body) for name, body in stats}, final
    finally:
        if opts.native:
            server.kill()
            server.wait()
            log.close()
        else:
            docker("rm", "-f", cid)


def setup(opts, lab, profile, token):
    subprocess.run(["openssl", "req", "-newkey", "rsa:2048", "-x509", "-nodes", "-days", "1", "-subj",
                    "/CN=localhost", "-addext", "subjectAltName=DNS:localhost", "-addext",
                    "basicConstraints=critical,CA:FALSE", "-keyout", lab / "key", "-out", lab / "cert"],
                   check=True, stderr=subprocess.DEVNULL)
    (lab / "projects").mkdir(mode=0o700)
    project = dict(id="gather", max_in_flight=32, idle_timeout_ms=3000, sql_log_bytes=1 << 20,
                   max_live_keys_per_store=100_000, data_log_bytes=opts.log_mib << 20, credentials=[dict(
                       id="owner", role="admin", expires_unix_seconds=4102444800,
                       token_sha256=hashlib.sha256(bytes.fromhex(token)).hexdigest())])
    if profile == "economy":
        project["economy_data_bytes"] = 256 << 20
    (lab / "config").write_text(json.dumps(dict(
        bind="127.0.0.1:0", data_root=str(lab / "projects"), tls_cert=str(lab / "cert"),
        tls_key=str(lab / "key"), max_connections=64, max_concurrent_wakes=4, max_queued_wakes=8,
        timeout_ms=15000, projects=[project])))


def check_stats(profile, arm, clients, writes, stats):
    """Every write is in one synchronized group of the intended arm. Returns the sync count."""
    gather = stats["GATHER_STATS"]
    syncs = stats["ECONOMY_STATS"]["group_syncs"] if profile == "economy" else gather["rounds"]
    if (gather["profile"] != profile or gather["enabled"] != bool(arm) or gather["records"] != writes
            or not 0 < syncs <= writes or ((clients == 1 or not arm) and gather["waits"])):
        raise RuntimeError(f"unexpected counters for {writes} writes: {stats}")
    return syncs


def trial(opts, profile, clients, arm):
    with tempfile.TemporaryDirectory(dir=opts.work, prefix="gather-") as folder:
        lab, token = Path(folder).resolve(), secrets.token_hex(32)
        setup(opts, lab, profile, token)
        spec = dict(ops=lane_ops(opts.ops, clients, opts.pattern), pool=opts.pool, value_bytes=opts.value_bytes,
                    pattern=opts.pattern, burst=opts.burst, gap_ms=opts.gap_ms, seed=opts.seed)
        seeded, stats, _ = serve(opts, lab, 0, token, dict(spec, phase="seed"))
        check_stats(profile, 0, 1, seeded["writes"], stats)
        result, stats, usage = serve(opts, lab, arm, token, dict(spec, phase="load"))
        syncs = check_stats(profile, arm, clients, result["writes"], stats)
        final, _, _ = serve(opts, lab, 0, token, dict(spec, phase="restart"))
    if usage:
        result["resources"].update(memory_peak=usage.get("memory.peak"), memory_events=usage["memory.events"])
    return dict(profile=profile, clients=clients, arm=arm, lane_ops=spec["ops"], **result, **final,
                syncs=syncs, stats=stats)


def report(profile, clients, rows):
    """Medians per arm with the trial range, and how often gather won its adjacent pair."""
    pairs = [sorted(rows[i:i + 2], key=lambda r: r["arm"]) for i in range(0, len(rows), 2)]
    metrics = {"ops/s": lambda r: r["ops_per_sec"], "syncs": lambda r: r["syncs"]}
    for kind in ("write",) + KINDS:
        for q in ("p50_us", "p99_us"):
            metrics[f"{kind} {q}"] = lambda r, kind=kind, q=q: r["latency"][kind][q]
    if rows[0]["resources"]:
        metrics["cpu us/op"] = lambda r: r["resources"]["cpu_us_per_op"]
        metrics["throttled us"] = lambda r: r["resources"]["cpu"].get("throttled_usec", 0)
        metrics["anon KiB"] = lambda r: r["resources"]["memory_stat_end"]["anon"] / 1024
        if all(r["resources"]["memory_peak"] for r in rows):
            metrics["peak KiB"] = lambda r: r["resources"]["memory_peak"] / 1024
    lines = [f"{profile} clients={clients} control -> gather, median [min..max]"]
    for name, get in metrics.items():
        a, b = ([get(r) for r in rows if r["arm"] == arm] for arm in (0, 1))
        ma, mb = statistics.median(a), statistics.median(b)
        better = sum(get(y) > get(x) if name == "ops/s" else get(y) < get(x) for x, y in pairs)
        change = f"{(mb / ma - 1) * 100:+.1f}%" if ma else "n/a"
        lines.append(f"  {name:17} {ma:9.1f} [{min(a):.1f}..{max(a):.1f}] -> {mb:9.1f} "
                     f"[{min(b):.1f}..{max(b):.1f}] {change:>7} better {better}/{len(pairs)}")
    return "\n".join(lines)


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--sdk", type=Path, required=True, help="directory with emda_db.py")
    parser.add_argument("--work", type=Path, required=True, help="private directory on the disk under test")
    parser.add_argument("--profiles", nargs="+", choices=["economy", "ordinary"], default=["economy", "ordinary"])
    parser.add_argument("--pattern", choices=["steady", "burst", "depart"], default="steady")
    parser.add_argument("--clients", type=int, nargs="+", default=[4])
    parser.add_argument("--cycles", type=int, default=2, help="ABBA cycles per cell")
    parser.add_argument("--ops", type=int, default=8000, help="operations per trial, rounded to blocks of 10 per lane")
    parser.add_argument("--burst", type=int, default=20, help="operations per lane and burst")
    parser.add_argument("--gap-ms", type=float, default=20, help="pause between bursts")
    parser.add_argument("--pool", type=int, default=64, help="overwritten keys per lane")
    parser.add_argument("--value-bytes", type=int, default=64)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--memory", type=int, default=512, help="server MiB, Docker only")
    parser.add_argument("--log-mib", type=int, default=128, help="data_log_bytes")
    parser.add_argument("--native", action="store_true", help="no Docker, no cgroup metrics; needs Python 3.15")
    opts = parser.parse_args(argv)
    if min(opts.clients + [opts.cycles, opts.ops, opts.burst, opts.pool]) < 1 or opts.gap_ms < 0 \
            or not 32 <= opts.value_bytes <= 64 << 10 or max(opts.clients) > 32:
        parser.error("counts must be positive, clients at most 32 and values 32 bytes to 64 KiB")
    for clients in opts.clients:  # a session serves 8,192 requests
        if max(lane_ops(opts.ops, clients, opts.pattern)) + opts.pool > 8000:
            parser.error("at most 8000 operations and pool keys per lane")
    opts.binary, opts.sdk, opts.work = (p.resolve(strict=True) for p in (opts.binary, opts.sdk, opts.work))
    return opts


def main(argv=None):
    opts = parse(argv)
    digest = hashlib.sha256(opts.binary.read_bytes()).hexdigest()
    settings = {k: getattr(opts, k) for k in
                ("pattern", "burst", "gap_ms", "pool", "value_bytes", "seed", "memory", "log_mib", "native")}
    for profile in opts.profiles:
        for clients in opts.clients:
            rows = []
            for arm in [0, 1, 1, 0] * opts.cycles:
                rows.append(trial(opts, profile, clients, arm))
                print(json.dumps(dict(rows[-1], binary=digest, settings=settings)), flush=True)
            print(report(profile, clients, rows), file=sys.stderr, flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["client"]:
        request = json.loads(sys.argv[2])
        print(json.dumps(dict(seed=seed, load=load, restart=restart)[request["phase"]](request)))
    else:
        main()
