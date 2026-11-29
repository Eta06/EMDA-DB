"""Compare cold and warm PostgreSQL analytical reads in a private Linux fixture."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from .sql_analytical import workload

RELATIONS = ('events', 'kinds', 'events_pkey', 'kinds_pkey')
READ_BYTES = "SELECT split_part(split_part(pg_read_file('/proc/self/io'), 'read_bytes: ', 2), E'\\n', 1)::bigint"


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


@contextmanager
def postgres(image, data, cpus):
    identity = docker('image', 'inspect', image, '--format', '{{.Id}}')
    container = docker(
        'run', '-d', '--pull', 'never', '--network', 'none', '--cpuset-cpus', cpus,
        '--user', f'{os.getuid()}:{os.getgid()}',
        '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', '-e', 'PGDATA=/fixture/db',
        '--mount', f'type=bind,source={data},target=/fixture', image,
        '-c', 'listen_addresses=', '-c', 'fsync=on', '-c', 'synchronous_commit=on',
        '-c', 'full_page_writes=on', '-c', 'jit=off', '-c', 'shared_buffers=64MB',
        '-c', 'io_method=sync', '-c', 'max_parallel_workers_per_gather=0',
        '-c', 'default_transaction_isolation=serializable',
    )
    try:
        for _ in range(60):
            ready = subprocess.run(
                ['docker', 'exec', container, 'sh', '-c',
                 'test "$(head -n 1 "$PGDATA/postmaster.pid" 2>/dev/null)" = 1 '
                 '&& pg_isready -q -U postgres'], check=False,
            )
            if ready.returncode == 0:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError(docker('logs', container))
        yield container, identity
    finally:
        docker('stop', '--time', '10', container)
        docker('rm', container)


class Session:
    def __init__(self, client):
        self.client = client

    def request(self, command):
        self.client.stdin.write(command + '\n\\echo __analytical_done__\n')
        self.client.stdin.flush()
        rows = []
        elapsed = None
        for line in self.client.stdout:
            line = line.rstrip('\n')
            if line == '__analytical_done__':
                return rows, elapsed
            if line.startswith('Time: '):
                elapsed = float(line.split()[1])
            else:
                rows.append(line)
        raise RuntimeError('PostgreSQL client exited mid-command')

    def sql(self, statement):
        return self.request(statement + ';')[0]

    def execute(self, expected):
        rows, elapsed = self.request('EXECUTE analytical;')
        assert [[int(value) for value in row.split('|')] for row in rows] == expected
        assert elapsed is not None
        return elapsed


def evict(session, relations, relation_names, relation_nodes):
    evictions = session.sql(
        'SELECT e.buffers_skipped FROM unnest(ARRAY[' + relation_names + ']) AS r(relation) '
        'CROSS JOIN LATERAL pg_buffercache_evict_relation(r.relation) AS e'
    )
    assert evictions == ['0'] * len(RELATIONS), evictions
    assert session.sql(
        'SELECT count(*) FROM pg_buffercache WHERE reldatabase = '
        '(SELECT oid FROM pg_database WHERE datname = current_database()) '
        f'AND relfilenode IN ({relation_nodes})'
    ) == ['0']
    for path in relations:
        with path.open('rb') as descriptor:
            os.posix_fadvise(descriptor.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def measure(session, data, fixture):
    session.sql('CREATE EXTENSION pg_buffercache')
    session.sql('CREATE TABLE events (id INTEGER PRIMARY KEY, kind INTEGER NOT NULL, '
                'val INTEGER NOT NULL, active BOOLEAN NOT NULL)')
    session.sql('CREATE TABLE kinds (id INTEGER PRIMARY KEY, tier INTEGER NOT NULL)')
    session.sql('INSERT INTO events SELECT id, id % 64, id % 1024, id % 5 = 0 '
                f"FROM generate_series(0, {fixture['rows'] - 1}) id")
    session.sql('INSERT INTO kinds SELECT id, id % 8 FROM generate_series(0, 63) id')
    session.sql('VACUUM ANALYZE')
    session.sql('CHECKPOINT')
    settings = {key: session.sql(f'SHOW {key}')[0] for key in (
        'fsync', 'synchronous_commit', 'full_page_writes', 'wal_sync_method',
        'default_transaction_isolation', 'jit', 'shared_buffers', 'io_method',
        'max_parallel_workers_per_gather',
    )}
    version, = session.sql('SELECT version()')
    names = ','.join(f"'{name}'::regclass" for name in RELATIONS)
    raw_paths = session.sql(f'SELECT pg_relation_filepath(oid) FROM pg_class WHERE oid IN ({names})')
    assert len(raw_paths) == len(RELATIONS)
    relations = [data / 'db' / path for path in raw_paths]
    assert all(path.is_file() and path.stat().st_size < 1 << 30 for path in relations)
    nodes = ','.join(str(int(path.name)) for path in relations)
    session.request('\\timing on')
    results = []
    for name, query, expected in fixture['queries']:
        session.sql(f'PREPARE analytical AS {query}')
        session.execute(expected)
        plan, = session.sql(f"SELECT current_setting('block_size')")
        samples = []
        for _ in range(fixture['samples']):
            evict(session, relations, names, nodes)
            before = int(session.sql(READ_BYTES)[0])
            cold_ms = session.execute(expected)
            after = int(session.sql(READ_BYTES)[0])
            warm_ms = session.execute(expected)
            warm_after = int(session.sql(READ_BYTES)[0])
            assert after > before and warm_after >= after, (name, before, after, warm_after)
            samples.append(dict(cold_ms=cold_ms, warm_ms=warm_ms,
                                cold_storage_read_bytes=after-before,
                                warm_storage_read_bytes=warm_after-after))
        session.sql('DEALLOCATE analytical')
        results.append(dict(case=name, result_rows=len(expected), samples=samples))
    return dict(version=version, settings=settings, block_size=int(plan),
                relation_bytes=sum(path.stat().st_size for path in relations),
                rows=fixture['rows'], results=results)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('manifest', type=Path)
    cli.add_argument('--work', type=Path, required=True)
    cli.add_argument('--image', default='postgres:19.0-bookworm')
    cli.add_argument('--cpus', default='0-1')
    args = cli.parse_args()
    if not hasattr(os, 'posix_fadvise'):
        cli.error('Linux file-cache advice is required')
    fixture = json.loads(args.manifest.read_text())
    if fixture != workload():
        raise ValueError('manifest differs from the generated 50,000-row analytical workload')
    with tempfile.TemporaryDirectory(dir=args.work.resolve(strict=True)) as directory:
        data = Path(directory)
        with postgres(args.image, data, args.cpus) as (container, identity):
            cmd = ['docker', 'exec', '-i', container, 'psql', '-qXAt', '-U', 'postgres',
                   '-d', 'postgres', '-v', 'ON_ERROR_STOP=1']
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, bufsize=1) as client:
                try:
                    result = measure(Session(client), data, fixture)
                finally:
                    client.stdin.close()
            if client.returncode:
                raise RuntimeError(f'PostgreSQL client exited {client.returncode}')
    print(json.dumps(dict(image=identity, cpus=args.cpus, **result)))


if __name__ == '__main__':
    main()
