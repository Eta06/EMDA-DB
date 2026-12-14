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


def trial(width, index, engine, digest, binaries):
    name = f'{width}-{index}-{engine}'
    data = json.loads(Path('results', name + '.json').read_text())
    check(data['name'] == engine and data['clients'] == 1 and data['budget'] == 'equal-total', name)
    b = data['benchmark']
    check(b['digest_sha256'] == digest and b['workload'] == 'atomic-insert', name)
    check((b['keys'], b['width'], b['warmup_keys'], b['verified'], b['value_bytes'])
          == (4096, width, width, 4096 + width, 1024), name)
    check(b['profile']['durability']['durable_per_write'] is True, name)
    samples = sorted(b['commit_ns'])
    check(len(samples) == 4096 // width and samples[0] > 0 and sum(samples) <= b['wall_ns'], name)
    check(samples[(len(samples)-1)//2]/1000 == b['p50_us'] and samples[(99*len(samples)-1)//100]/1000 == b['p99_us'], name)
    check(math.isclose(b['keys_s'], 4096e9/b['wall_ns']), name)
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
    engines = ['sqlite', 'ordinary', 'postgres', 'economy', 'redis']
    orders = [line.split()[:3] for line in Path('order.log').read_text().splitlines()]
    expected = [[str(width), str(i+1), engine] for i in range(5)
                for engine in engines[i:] + engines[:i]
                for width in ((16, 64) if i % 2 == 0 else (64, 16))]
    check(orders == expected and len(list(Path('results').glob('*.json'))) == 50, 'order')
    digests = {}
    for width in (16, 64):
        digest = hashlib.sha256()
        for i in range(4096 + width):
            digest.update(f'kvbench_disposable_trial_r0:k{i:07}'.encode())
            digest.update(hashlib.shake_256(i.to_bytes(8, 'big')).digest(1024))
        digests[width] = digest.hexdigest()
    binaries = set()
    print('| Deployment | Width | Keys/s | Range | p50 µs | p99 µs | Client µs/key | Server µs/key | Total µs/key |')
    print('|---|---:|---:|---:|---:|---:|---:|---:|---:|')
    changes = []
    for engine in engines:
        runs = {}
        for width in (16, 64):
            runs[width] = [trial(width, n, engine, digests[width], binaries) for n in range(1, 6)]
            rate, p50, p99, driver, server, cost = zip(*runs[width])
            worker = '—' if engine == 'sqlite' else f'{median(server):.2f}'
            print(f'| {engine} | {width} | {median(rate):,.0f} | {min(rate):,.0f}–{max(rate):,.0f} | '
                  f'{median(p50):,.0f} | {median(p99):,.0f} | {median(driver):.2f} | {worker} | {median(cost):.2f} |')
        ratios = [b[0]/a[0] for a, b in zip(runs[16], runs[64])]
        changes.append(f'{engine} {median(ratios):.2f}x ({sum(v>1 for v in ratios)}/5)')
    check(len(binaries) == 1, 'multiple EMDA builds')
    print('\nMedian paired rate ratio and wins for width 64 over 16, ' + ', '.join(changes) + '.')
    print(f'\nEMDA server SHA-256 `{binaries.pop()}`.')


if __name__ == '__main__':
    main()
