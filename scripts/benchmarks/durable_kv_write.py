"""Durable KV requests through Redis or LMDB, with full reopen checks."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from threading import Barrier
import time

from .document_contention import resources, server_scope
from .services import LocalService
from .telemetry import read

MAX_SCALE_KEYS = 40_000_000
DEFAULT_REDIS_MEMORY_MIB = 2048


def entry(index):
    key = index.to_bytes(8, "big")
    return key, key + b"x" * 56


def peak_rss_kib(process):
    status = read(f"/proc/{process}/status") or ""
    return next((int(line.split()[1]) for line in status.splitlines()
                 if line.startswith("VmHWM:")), None)


def drive(clients, requests, batch, writers, scope=None, readers=None, streamed=False):
    started_at = None

    def start_clock():
        nonlocal started_at
        started_at = time.perf_counter_ns()

    gate = Barrier(clients + 1, action=start_clock, timeout=15)

    def worker(index):
        write = writers[index]
        offset = index * requests * batch
        entries = None if streamed else [entry(i) for i in range(offset, offset + requests * batch)]
        samples = []
        read_samples = []
        gate.wait()
        for start in range(0, requests * batch, batch):
            if entries is None:
                chunk = [entry(i) for i in range(offset + start, offset + start + batch)]
                begin = time.perf_counter_ns()
            else:
                begin = time.perf_counter_ns()
                chunk = entries[start:start + batch]
            write(chunk)
            samples.append(time.perf_counter_ns() - begin)
            if readers is not None:
                key, expected = chunk[0]
                begin = time.perf_counter_ns()
                if readers[index](key) != expected:
                    raise ValueError("read-after-write differs from acknowledged value")
                read_samples.append(time.perf_counter_ns() - begin)
        return samples, read_samples

    with ThreadPoolExecutor(clients) as pool:
        handles = [pool.submit(worker, i) for i in range(clients)]
        before = resources(scope)
        gate.wait()
        samples = [handle.result() for handle in handles]
        elapsed = time.perf_counter_ns() - started_at
        after = resources(scope)
    writes, reads = zip(*samples)
    result = {"wall_ns": elapsed, "samples_ns": writes,
              "resources_before": before, "resources_after": after}
    if readers is not None:
        result["read_samples_ns"] = reads
    return result


def run_redis(args):
    from contextlib import ExitStack
    import redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    service = LocalService("redis", args.directory, args.server_cpus, image=args.redis_image,
                           memory_limit_bytes=args.redis_memory_mib << 20)

    def connect():
        return redis.Redis(host="127.0.0.1", port=service.port, socket_timeout=15,
                           socket_connect_timeout=5, retry=Retry(NoBackoff(), 0))

    def writer(client):
        def write(entries):
            if len(entries) == 1:
                ok = client.set(*entries[0])
            else:
                ok = client.mset(dict(entries))
            if ok is not True:
                raise ValueError("Redis did not acknowledge the request")
        return write

    try:
        service.start()
        with ExitStack() as stack:
            clients = [stack.enter_context(connect()) for _ in range(args.clients)]
            settings = clients[0].config_get("appendonly", "appendfsync", "no-appendfsync-on-rewrite")
            if settings != {"appendonly": "yes", "appendfsync": "always", "no-appendfsync-on-rewrite": "no"}:
                raise ValueError(f"Redis durability settings differ: {settings}")
            for client in clients:
                client.ping()
            version = clients[0].info("server")["redis_version"]
            idle = clients[0].info("memory")["used_memory_rss"]
            totals = drive(args.clients, args.requests, args.batch,
                           [writer(client) for client in clients], server_scope(service),
                           [client.get for client in clients] if args.read_after_write else None, args.scale)
            server_pid = service.container_state().get("Pid")
            totals.update(settings=settings, engine_version=version, driver_version=redis.__version__,
                          server_idle_reported_rss=idle, service=service.metadata(),
                          server_peak_rss_kib=peak_rss_kib(server_pid) if server_pid else None)
        service.stop()
        service.start()
        count = args.clients * args.requests * args.batch
        with connect() as reopened:
            if reopened.dbsize() != count:
                raise ValueError("Redis reopened key count differs from the fixture")
            chunk_size = 4096 if args.scale else count
            for start in range(0, count, chunk_size):
                expected = [entry(i) for i in range(start, min(start + chunk_size, count))]
                if reopened.mget([key for key, _ in expected]) != [value for _, value in expected]:
                    raise ValueError("Redis reopen differs from the fixture")
        return totals
    finally:
        service.close()


def run_lmdb(args):
    import lmdb

    library = {} if args.lmdb_series is None else {"lib_version": args.lmdb_series}

    count = args.clients * args.requests * args.batch
    map_size = max(32 << 20, count * 512) if args.scale else 32 << 20

    def open_env(directory):
        return lmdb.open(directory, map_size=map_size, sync=True, metasync=True,
                         writemap=False, map_async=False, **library)

    with tempfile.TemporaryDirectory(prefix="lmdb-kv-", dir=args.directory) as directory:
        env = open_env(directory)
        try:
            def write(entries):
                with env.begin(write=True) as tx:
                    for key, value in entries:
                        if not tx.put(key, value, overwrite=False):
                            raise ValueError("LMDB refused a unique key")

            def read(key):
                with env.begin() as tx:
                    return tx.get(key)

            totals = drive(args.clients, args.requests, args.batch, [write] * args.clients,
                           readers=[read] * args.clients if args.read_after_write else None, streamed=args.scale)
            totals.update(settings=env.flags(), engine_version=lmdb.version(**library),
                          driver_version=lmdb.__version__)
        finally:
            env.close()
        with open_env(directory) as reopened:
            count = args.clients * args.requests * args.batch
            with reopened.begin() as tx:
                if tx.stat()["entries"] != count or any(
                        tx.get(key) != value for key, value in map(entry, range(count))):
                    raise ValueError("LMDB reopen differs from the fixture")
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=("redis", "lmdb"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("clients", type=int, choices=(1, 3, 8, 16))
    parser.add_argument("requests", type=int)
    parser.add_argument("batch", type=int)
    parser.add_argument("--server-cpus", default="2-3")
    parser.add_argument("--redis-image", default="redis:8.12.0")
    parser.add_argument("--redis-memory-mib", type=int, default=DEFAULT_REDIS_MEMORY_MIB,
                        help="Docker memory limit in MiB for the Redis fixture (default 2048)")
    parser.add_argument("--lmdb-series", type=int, choices=(0, 1),
                        help="explicitly select the LMDB 0.9 or 1.0 engine in a dual-engine binding")
    parser.add_argument("--read-after-write", action="store_true")
    parser.add_argument("--scale", action="store_true")
    args = parser.parse_args()
    args.directory = args.directory.resolve(strict=True)
    if args.redis_memory_mib < 1:
        parser.error("--redis-memory-mib must be positive")
    if args.scale:
        if not (args.requests > 0 and 1 <= args.batch <= 1024
                and args.clients * args.requests * args.batch <= MAX_SCALE_KEYS):
            parser.error("unsupported scale request dimensions")
    elif (args.requests, args.batch) not in ((1, 1), (1000, 1), (1, 1000)):
        parser.error("unsupported request dimensions")
    if args.read_after_write and args.batch != 1:
        parser.error("read-after-write requires single-key requests")
    if args.lmdb_series is not None and args.engine != "lmdb":
        parser.error("--lmdb-series is only valid for LMDB")
    result = run_redis(args) if args.engine == "redis" else run_lmdb(args)
    result["peak_rss_kib"] = peak_rss_kib("self")
    print(json.dumps(dict(result, engine=args.engine, clients=args.clients,
                          requests_per_client=args.requests, keys_per_request=args.batch,
                          verified_after_reopen=args.clients * args.requests * args.batch)))


if __name__ == "__main__":
    main()
