"""Run a matched analytical SQL fixture across EMDA, SQLite, PostgreSQL, and pgrust."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

from .sql_postgres import server_cluster

ROWS = 50_000
SAMPLES = 30


def workload(include_reverse_join=False):
    counts = [0] * 64
    sums = [0] * 64
    filtered = []
    for index in range(ROWS):
        kind = index % 64
        value = index % 1024
        counts[kind] += 1
        sums[kind] += value
        if index % 5 == 0 and value >= 512:
            filtered.append(value)
    join_expected = [[tier, sum(counts[tier::8]), sum(sums[tier::8])] for tier in range(8)]
    queries = [
        ["scan", "SELECT MIN(val), MAX(val), SUM(val) FROM events",
         [[0, 1023, sum(sums)]]],
        ["filter", "SELECT COUNT(*), SUM(val) FROM events WHERE val >= 512 AND active = TRUE",
         [[len(filtered), sum(filtered)]]],
        ["group", "SELECT kind, COUNT(*), SUM(val) FROM events GROUP BY kind ORDER BY kind",
         [[kind, counts[kind], sums[kind]] for kind in range(64)]],
        ["join_group", "SELECT k.tier, COUNT(*), SUM(e.val) FROM events e JOIN kinds k ON e.kind = k.id GROUP BY k.tier ORDER BY k.tier",
         join_expected],
    ]
    if include_reverse_join:
        queries.append([
            "reverse_join_group",
            "SELECT k.tier, COUNT(*), SUM(e.val) FROM kinds k JOIN events e ON e.kind = k.id GROUP BY k.tier ORDER BY k.tier",
            join_expected,
        ])
    return {
        "rows": ROWS,
        "samples": SAMPLES,
        "queries": queries,
    }


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _rss_bytes(ru_maxrss):
    return int(ru_maxrss) if sys.platform == "darwin" else int(ru_maxrss) * 1024


def _run_measured(cmd, env=None):
    """Run one subprocess and return stdout plus exact wait4 CPU and peak RSS."""
    start = time.perf_counter()
    # Capture both streams in files so neither can block while wait4 reaps the child.
    with tempfile.TemporaryFile(mode="w+t") as stdout, tempfile.TemporaryFile(mode="w+t") as stderr:
        with subprocess.Popen(cmd, stdout=stdout, stderr=stderr, env=env) as proc:
            _, status, usage = os.wait4(proc.pid, 0)
            code = proc.returncode = os.waitstatus_to_exitcode(status)
        wall_s = time.perf_counter() - start
        if code != 0:
            stderr.seek(0)
            raise RuntimeError(f"command {cmd!r} exited {code}: {stderr.read().strip()}")
        stdout.seek(0)
        output = stdout.read()
    return output, {
        "wall_s": wall_s,
        "user_s": usage.ru_utime,
        "sys_s": usage.ru_stime,
        "cpu_s": usage.ru_utime + usage.ru_stime,
        "peak_rss_bytes": _rss_bytes(usage.ru_maxrss),
    }


def _validate_trial(records, runner, plan, compare_cache):
    expected = {name: len(rows) for name, _, rows in plan["queries"]}
    backends = {"sqlite"} if runner == "sqlite" else {"emda-ordinary", "emda-checkpoint"}
    if len(records) != len(backends) or {record["backend"] for record in records} != backends:
        raise ValueError(f"{runner}: unexpected benchmark backends")
    for record in records:
        results = record["results"]
        if record["rows"] != plan["rows"] or len(results) != len(expected) or {
            item["case"]: item["result_rows"] for item in results
        } != expected:
            raise ValueError(f"{runner}: unexpected benchmark results")
        for item in results:
            if len(item["samples_us"]) != plan["samples"]:
                raise ValueError(f"{runner}/{item['case']}: unexpected sample count")
            if compare_cache:
                cold = item["cold_log_samples"]
                if len(cold) != plan["samples"] or any(
                    sample["storage_read_bytes"] <= 0 or sample["warm_storage_read_bytes"] != 0
                    for sample in cold
                ):
                    raise ValueError(f"{runner}/{item['case']}: invalid cold/warm cache evidence")


def _quantiles_ms(samples_us):
    ordered = sorted(samples_us)
    p50 = statistics.median(ordered) / 1000.0
    p95 = ordered[int(0.95 * (len(ordered) - 1))] / 1000.0
    return {"p50_ms": round(p50, 4), "p95_ms": round(p95, 4), "n": len(ordered)}


def run_suite(args, plan):
    """Run rotated rounds comparing baseline/candidate EMDA, SQLite, PostgreSQL, and pgrust."""
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    manifest = work / "workload.json"
    manifest.write_text(json.dumps(plan, indent=2) + "\n")
    compare_cache = ["--compare-log-cache"] if args.compare_log_cache else []
    prefix_cmd = ["taskset", "-c", args.cpus] if args.cpus else []

    candidate = args.candidate_bin.resolve(strict=True)
    baseline = args.baseline_bin.resolve(strict=True) if args.baseline_bin else None

    engines = []
    if baseline is not None:
        engines.append(("emda-baseline", [
            *prefix_cmd, str(baseline), str(manifest), *compare_cache,
        ]))
    engines.append(("emda-candidate", [
        *prefix_cmd, str(candidate), str(manifest), *compare_cache,
    ]))
    engines.append(("sqlite", [
        *prefix_cmd, str(candidate), str(manifest), *compare_cache, "--sqlite",
    ]))

    trials = []
    for round_idx in range(args.rounds):
        order = engines[round_idx % len(engines):] + engines[:round_idx % len(engines)]
        for label, cmd in order:
            env = os.environ.copy()
            env["TMPDIR"] = str(work)
            stdout, res = _run_measured(cmd, env=env)
            records = [json.loads(line) for line in stdout.splitlines() if line.strip()]
            _validate_trial(records, label, plan, args.compare_log_cache)
            trials.append({
                "round": round_idx,
                "runner": label,
                "resources": res,
                "records": records,
            })

    external = {}
    if args.pg_bin is not None and (args.pg_bin / "postgres").is_file():
        pg_trials = []
        for round_idx in range(args.rounds):
            with tempfile.TemporaryDirectory(dir=work, prefix=f"pg-r{round_idx}-") as pg_dir:
                ns = argparse.Namespace(
                    backend="postgresql",
                    server_bin=args.pg_bin.resolve(strict=True),
                    client_bin=(args.client_bin or args.pg_bin).resolve(strict=True),
                    work=Path(pg_dir),
                )
                pg_trials.append({"round": round_idx, "record": measure(ns, plan)})
        external["postgresql"] = {"status": "ok", "trials": pg_trials}
    else:
        external["postgresql"] = {
            "status": "unavailable",
            "reason": "no --pg-bin directory containing a postgres executable was provided",
        }

    if args.pgrust_bin is not None and (args.pgrust_bin / "postgres").is_file():
        client_bin = (args.client_bin or args.pg_bin or args.pgrust_bin).resolve(strict=True)
        for mode in ("pgrust-row", "pgrust-columnar"):
            mode_trials = []
            for round_idx in range(args.rounds):
                with tempfile.TemporaryDirectory(dir=work, prefix=f"{mode}-r{round_idx}-") as d:
                    ns = argparse.Namespace(
                        backend=mode,
                        server_bin=args.pgrust_bin.resolve(strict=True),
                        client_bin=client_bin,
                        work=Path(d),
                    )
                    mode_trials.append({"round": round_idx, "record": measure(ns, plan)})
            external[mode] = {"status": "ok", "trials": mode_trials}
    else:
        reason = "pgrust binary is not installed in this environment (pass --pgrust-bin to enable)"
        external["pgrust-row"] = {"status": "unavailable", "reason": reason}
        external["pgrust-columnar"] = {"status": "unavailable", "reason": reason}

    # Pool samples by (runner, backend, cache, case).
    pooled = {}
    for trial in trials:
        runner = trial["runner"]
        for rec in trial["records"]:
            backend = rec["backend"]
            for item in rec["results"]:
                case = item["case"]
                pooled.setdefault((runner, backend, "warm", case), []).extend(item["samples_us"])
                if "cold_log_samples" in item:
                    pooled.setdefault((runner, backend, "cold", case), []).extend(
                        s["elapsed_us"] for s in item["cold_log_samples"]
                    )
    for ext_name, ext_data in external.items():
        if ext_data["status"] != "ok":
            continue
        for t in ext_data["trials"]:
            for item in t["record"]["results"]:
                pooled.setdefault((ext_name, ext_name, "warm", item["case"]), []).extend(
                    item["samples_us"]
                )

    summary = [
        {"runner": r, "backend": b, "cache": c, "case": q, **_quantiles_ms(vals)}
        for (r, b, c, q), vals in sorted(pooled.items())
    ]
    return {
        "host": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "rounds": args.rounds,
        "compare_log_cache": args.compare_log_cache,
        "cpus": args.cpus,
        "rows": plan["rows"],
        "samples_per_round": plan["samples"],
        "binaries": {
            "candidate": {"path": str(candidate), "sha256": _sha256(candidate)},
            "baseline": (
                {"path": str(baseline), "sha256": _sha256(baseline)} if baseline else None
            ),
        },
        "summary": summary,
        "trials": trials,
        "external": external,
    }


def measure(args, plan):
    baseline = args.backend == "postgresql"
    with server_cluster(args.server_bin, args.client_bin, args.work,
                        "postgresql" if baseline else "pgrust") as (conn, _):
        psql = [args.client_bin / "psql", "-X", *conn, "-d", "postgres", "-At", "-v", "ON_ERROR_STOP=1"]

        def sql(command):
            return subprocess.check_output([*psql, "-c", command], text=True).strip()

        columnar = args.backend == "pgrust-columnar"
        if columnar:
            sql("CREATE ACCESS METHOD pgrcolumnar TYPE TABLE HANDLER heap_tableam_handler")
        id_constraint = "NOT NULL" if columnar else "PRIMARY KEY"
        sql(f"CREATE TABLE events (id INTEGER {id_constraint}, kind INTEGER NOT NULL, val INTEGER NOT NULL, active BOOLEAN NOT NULL)"
            + (" USING pgrcolumnar" if columnar else ""))
        sql("CREATE TABLE kinds (id INTEGER PRIMARY KEY, tier INTEGER NOT NULL)")
        sql(f"INSERT INTO events SELECT id, id % 64, id % 1024, id % 5 = 0 FROM generate_series(0, {plan['rows'] - 1}) id")
        sql("INSERT INTO kinds SELECT id, id % 8 FROM generate_series(0,63) id")
        sql("VACUUM ANALYZE")
        settings = sql("SELECT version(); SHOW fsync; SHOW synchronous_commit; SHOW full_page_writes; "
                       "SHOW wal_sync_method; SHOW default_transaction_isolation; SHOW jit;").splitlines()
        access_method = sql("SELECT a.amname FROM pg_class c JOIN pg_am a ON c.relam = a.oid WHERE c.oid = 'events'::regclass")
        if access_method != ("pgrcolumnar" if columnar else "heap"):
            raise RuntimeError(f"unexpected events access method: {access_method}")
        summaries = []
        for name, query, expected in plan["queries"]:
            got = [[int(field) for field in row.split("|")] for row in sql(query).splitlines()]
            if got != expected:
                raise ValueError(f"{name}: result differs from the independent fixture")
            physical_plan = sql(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {query}")
            path = args.work / f"{name}.sql"
            path.write_text(query + ";\n")
            prefix = args.work / f"latency-{name}"
            run = subprocess.run([args.client_bin / "pgbench", *conn, "-n", "-M", "prepared",
                                  "-c", "1", "-j", "1", "-t", str(plan["samples"]), "-f", path,
                                  "-l", "--log-prefix", prefix, "postgres"],
                                 check=True, capture_output=True, text=True)
            samples = [int(line.split()[2]) for log in args.work.glob(prefix.name + ".*")
                       for line in log.read_text().splitlines()]
            if len(samples) != plan["samples"]:
                raise ValueError(f"{name}: wrong number of timing samples")
            summaries.append({"case": name, "samples_us": samples, "result_rows": len(got),
                              "pgbench_report": run.stdout, "plan": json.loads(physical_plan)})
        return {"backend": args.backend, "rows": plan["rows"], "settings": settings,
                "access_method": access_method, "results": summaries}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("workload", type=Path)
    cli.add_argument("--server-bin", type=Path)
    cli.add_argument("--client-bin", type=Path)
    cli.add_argument("--work", type=Path)
    cli.add_argument("--backend", choices=["postgresql", "pgrust-row", "pgrust-columnar"])
    cli.add_argument("--include-reverse-join", action="store_true")
    cli.add_argument("--suite", action="store_true",
                     help="Run rotated multi-engine comparison (EMDA, SQLite, PostgreSQL, pgrust)")
    cli.add_argument("--baseline-bin", type=Path)
    cli.add_argument("--candidate-bin", type=Path)
    cli.add_argument("--pg-bin", type=Path)
    cli.add_argument("--pgrust-bin", type=Path)
    cli.add_argument("--rounds", type=int, default=3)
    cli.add_argument("--cpus", type=str, default=None)
    cli.add_argument("--compare-log-cache", action="store_true")
    args = cli.parse_args()
    expected_plan = workload(include_reverse_join=args.include_reverse_join)
    if args.suite:
        if not (args.candidate_bin and args.work):
            cli.error("--suite requires --candidate-bin and --work")
        args.workload.write_text(json.dumps(expected_plan, indent=2) + "\n")
        print(json.dumps(run_suite(args, expected_plan)))
        return
    if args.backend is None:
        args.workload.write_text(json.dumps(expected_plan, indent=2) + "\n")
        return
    if not (args.server_bin and args.client_bin and args.work):
        cli.error("backend measurement requires server, client and work directories")
    args.server_bin = args.server_bin.resolve(strict=True)
    args.client_bin = args.client_bin.resolve(strict=True)
    args.work = args.work.resolve()
    plan = json.loads(args.workload.read_text())
    if plan != expected_plan:
        raise ValueError("fixture differs from the generated analytical workload")
    print(json.dumps(measure(args, plan)))


if __name__ == "__main__":
    main()
