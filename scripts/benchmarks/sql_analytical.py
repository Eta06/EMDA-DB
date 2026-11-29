"""Run a matched, warm analytical fixture on EMDA, PostgreSQL and pgrust."""

import argparse
import json
from pathlib import Path
import subprocess

from .sql_postgres import server_cluster

ROWS = 50_000
SAMPLES = 30


def workload():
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
    return {
        "rows": ROWS,
        "samples": SAMPLES,
        "queries": [
            ["scan", "SELECT MIN(val), MAX(val), SUM(val) FROM events",
             [[0, 1023, sum(sums)]]],
            ["filter", "SELECT COUNT(*), SUM(val) FROM events WHERE val >= 512 AND active = TRUE",
             [[len(filtered), sum(filtered)]]],
            ["group", "SELECT kind, COUNT(*), SUM(val) FROM events GROUP BY kind ORDER BY kind",
             [[kind, counts[kind], sums[kind]] for kind in range(64)]],
            ["join_group", "SELECT k.tier, COUNT(*), SUM(e.val) FROM events e JOIN kinds k ON e.kind = k.id GROUP BY k.tier ORDER BY k.tier",
             [[tier, sum(counts[tier::8]), sum(sums[tier::8])] for tier in range(8)]],
        ],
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
    args = cli.parse_args()
    if args.backend is None:
        args.workload.write_text(json.dumps(workload(), indent=2) + "\n")
        return
    if not (args.server_bin and args.client_bin and args.work):
        cli.error("backend measurement requires server, client and work directories")
    args.server_bin = args.server_bin.resolve(strict=True)
    args.client_bin = args.client_bin.resolve(strict=True)
    args.work = args.work.resolve()
    plan = json.loads(args.workload.read_text())
    if plan != workload():
        raise ValueError("fixture differs from the generated analytical workload")
    print(json.dumps(measure(args, plan)))


if __name__ == "__main__":
    main()
