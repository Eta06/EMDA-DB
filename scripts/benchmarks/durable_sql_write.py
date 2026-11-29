"""Compare durable SQL write requests using one or three prepared clients."""

import argparse
import json
from pathlib import Path
import subprocess

from .sql_postgres import server_cluster

SHAPES = [(1, 1), (1000, 1), (1, 1000)]


def pg_script(table, requests, batch, *, set_based=False):
    prefix = f"\\set i :i + 1\n\\set id (:client_id * {requests} + :i) * {batch}\n"
    statement = f"INSERT INTO {table} VALUES (:id, :id * 7);\n"
    if batch == 1:
        return prefix + statement
    if set_based:
        return (prefix + f"INSERT INTO {table} SELECT g, g * 7 "
                f"FROM generate_series(:id, :id + {batch - 1}) AS g;\n")
    return (prefix + "\\startpipeline\nBEGIN;\n" + statement
            + ("\\set id :id + 1\n" + statement) * (batch - 1)
            + "COMMIT;\n\\endpipeline\n")


def conn_psql(client, conn, sql):
    return subprocess.check_output([client / "psql", "-X", *conn, "-d", "postgres",
                                    "-At", "-v", "ON_ERROR_STOP=1", "-c", sql], text=True).strip()


def storage_counters(client, conn, table):
    counters = conn_psql(client, conn,
                         "SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(), '0/0')::bigint,"
                         f" pg_table_size('{table}'), pg_indexes_size('{table}')")
    wal, table_size, index_size = map(int, counters.split("|"))
    return {"wal_insert_position_bytes": wal, "table_bytes": table_size, "index_bytes": index_size}


def run_servers(args):
    backend = args.backend
    result = []
    with server_cluster(args.server_bin, args.client_bin, args.work, backend) as conn:
        settings = conn_psql(args.client_bin, conn,
                             "SELECT version(); SHOW fsync; SHOW synchronous_commit; SHOW full_page_writes; "
                             "SHOW wal_sync_method; SHOW default_transaction_isolation;").splitlines()
        for clients in (1, 3):
            for requests, batch in ([(1, 1000)] if args.set_based_only else SHAPES):
                table = f"write_{clients}_{requests}_{batch}"
                conn_psql(args.client_bin, conn,
                          f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, val INTEGER NOT NULL)")
                script = args.work / f"{table}.sql"
                script.write_text(pg_script(table, requests, batch, set_based=args.set_based_only))
                prefix = args.work / f"latency-{table}"
                storage_before = storage_counters(args.client_bin, conn, table)
                process = subprocess.run([args.client_bin / "pgbench", *conn, "-n", "-M", "prepared",
                                          "-c", str(clients), "-j", str(clients), "-t", str(requests),
                                          "-D", "i=-1", "-l", "--log-prefix", prefix, "-f", script,
                                          "postgres"], capture_output=True, text=True)
                if process.returncode:
                    raise RuntimeError(f"{table}: pgbench failed\n{process.stderr}\n{process.stdout}")
                storage_after = storage_counters(args.client_bin, conn, table)
                samples = [[] for _ in range(clients)]
                first_start, last_end = None, None
                for log in args.work.glob(prefix.name + ".*"):
                    for line in log.read_text().splitlines():
                        client, _, duration, _, seconds, micros, *_ = line.split()
                        if not duration.isdecimal():
                            raise ValueError(f"{table}: request failed: {line}")
                        duration, end_us = int(duration), int(seconds) * 1_000_000 + int(micros)
                        start_us = end_us - duration
                        samples[int(client)].append(duration * 1000)
                        first_start = start_us if first_start is None else min(first_start, start_us)
                        last_end = end_us if last_end is None else max(last_end, end_us)
                if any(len(client_samples) != requests for client_samples in samples):
                    raise ValueError(f"{table}: incomplete request logs\n{process.stdout}")
                result.append({"engine": backend, "table": table, "clients": clients,
                               "requests_per_client": requests, "rows_per_request": batch,
                               "wall_ns": (last_end - first_start) * 1000,
                               "client_samples_ns": samples, "pgbench_report": process.stdout,
                               "settings": settings,
                               "storage_before": storage_before, "storage_after": storage_after,
                               "set_based": args.set_based_only})
    with server_cluster(args.server_bin, args.client_bin, args.work, backend, initialize=False) as conn:
        for row in result:
            table = row.pop("table")
            count = row["clients"] * row["requests_per_client"] * row["rows_per_request"]
            actual = conn_psql(args.client_bin, conn, f"SELECT id,val FROM {table} ORDER BY id").splitlines()
            if actual != [f"{id}|{id * 7}" for id in range(count)]:
                raise ValueError(f"{table}: reopened rows differ from the fixture")
            row["verified_rows_after_reopen"] = count
    for row in result:
        print(json.dumps(row))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("backend", choices=["postgresql", "pgrust"])
    cli.add_argument("server_bin", type=Path)
    cli.add_argument("client_bin", type=Path)
    cli.add_argument("work", type=Path)
    cli.add_argument("--set-based-only", action="store_true",
                     help="measure only atomic batches as single INSERT ... SELECT statements")
    args = cli.parse_args()
    args.server_bin = args.server_bin.resolve(strict=True)
    args.client_bin = args.client_bin.resolve(strict=True)
    args.work = args.work.resolve()
    run_servers(args)


if __name__ == "__main__":
    main()
