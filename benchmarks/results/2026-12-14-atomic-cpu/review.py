"""Run in the archived evidence directory after extracting the trials."""
import hashlib
import json
import math
from pathlib import Path
from statistics import median


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def cpu(snapshot):
    events = dict(line.split() for line in snapshot['memory.events'].splitlines())
    check(events['oom'] == events['oom_kill'] == '0', 'OOM')
    return int(dict(line.split() for line in snapshot['cpu.stat'].splitlines())['usage_usec'])


def trial(size, index, engine, digest, binaries):
    name = f'{size}-{index}-{engine}'
    data = json.loads(Path('results', name + '.json').read_text())
    check(data['name'] == engine and data['clients'] == 1 and data['budget'] == 'equal-total', name)
    b = data['benchmark']
    check(b['digest_sha256'] == digest and b['workload'] == 'atomic-insert', name)
    check((b['keys'], b['width'], b['warmup_keys'], b['verified'], b['value_bytes'])
          == (2048, 16, 16, 2064, size), name)
    check(b['profile']['durability']['durable_per_write'] is True, name)
    samples = sorted(b['commit_ns'])
    check(len(samples) == 128 and samples[0] > 0 and sum(samples) <= b['wall_ns'], name)
    check(samples[63]/1000 == b['p50_us'] and samples[126]/1000 == b['p99_us'], name)
    check(math.isclose(b['keys_s'], 2048e9/b['wall_ns']), name)
    if engine in ('ordinary', 'economy'):
        binaries.add(data['sha256'])
    inner = b['write_cpu_us']
    roles = {'client'} if engine == 'sqlite' else {'client', 'server'}
    check(set(inner['before']) == set(inner['after']) == roles, name)
    costs = {}
    for role in roles:
        prefix = 'client_' if role == 'client' else ''
        lo, hi = inner['before'][role], inner['after'][role]
        check(type(lo) is int and type(hi) is int, name)
        check(cpu(data[prefix+'before']) <= lo < hi <= cpu(data[prefix+'after']), name)
        costs[role] = (hi - lo) / b['keys']
    return (b['keys_s'], b['p50_us'], b['p99_us'], costs['client'],
            costs.get('server', 0), sum(costs.values()))


def main():
    order = [line.split()[:3] for line in Path('order.log').read_text().splitlines()]
    engines = ['sqlite', 'ordinary', 'postgres', 'economy', 'redis']
    check(len(order) == len(list(Path('results').glob('*.json'))) == 50, 'trial count')
    binaries = set()
    print('| Bytes | Deployment | Keys/s | Range | p50 µs | p99 µs | Driver µs/key | Server µs/key | Combined µs/key |')
    print('|---:|---|---:|---|---:|---:|---:|---:|---:|')
    for size in (64, 4096):
        digest = hashlib.sha256()
        for i in range(2064):
            digest.update(f'kvbench_disposable_trial_r0:k{i:07}'.encode())
            digest.update(hashlib.shake_256(i.to_bytes(8, 'big')).digest(size))
        for i in range(5):
            actual = [e for s, n, e in order if int(s) == size and int(n) == i+1]
            check(actual == engines[i:] + engines[:i], 'launch order')
        for engine in engines:
            rate, p50, p99, driver, server, cost = zip(*(trial(size, n, engine, digest.hexdigest(), binaries)
                                        for n in range(1, 6)))
            worker = '—' if engine == 'sqlite' else f'{median(server):.2f}'
            print(f'| {size} | {engine} | {median(rate):,.0f} | {min(rate):,.0f}–{max(rate):,.0f} | '
                  f'{median(p50):,.0f} | {median(p99):,.0f} | {median(driver):.2f} | {worker} | {median(cost):.2f} |')
    check(len(binaries) == 1, 'multiple EMDA builds')
    print(f'\nEMDA server SHA-256 `{binaries.pop()}`.')


if __name__ == '__main__':
    main()
