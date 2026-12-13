"""Replay the ordinary Linux mixed traffic screen, including restart counts."""
import json
import math
from pathlib import Path
from statistics import median
import gather_mixed as driver


def verify(row, pattern, arm, ops, *, clients=4):
    settings = row['settings']
    lanes = driver.lane_ops(ops, clients, pattern)
    parameters = dict(pattern=pattern, burst=20, gap_ms=20.0, pool=64, value_bytes=64,
                      seed=1, memory=512, log_mib=128, native=False)
    if settings != parameters or row['lane_ops'] != lanes or row['clients'] != clients:
        raise ValueError('wrong workload')
    if row['profile'] != 'ordinary' or row['arm'] != arm:
        raise ValueError('wrong profile or order')
    n = sum(lanes)
    if (row['ops'], row['reads_verified'], row['writes'], row['final_live'], row['final_absent']) != (
            n, 2*n//5, 3*n//5, 64*clients+n//5, n//5):
        raise ValueError('incomplete load or restart')
    if row['syncs'] != driver.check_stats('ordinary', arm, clients, row['writes'], row['stats']):
        raise ValueError('sync count')
    for kind, count in [('get', 2), ('insert', 1), ('overwrite', 1), ('delete', 1), ('write', 3)]:
        sample = row['latency'][kind]
        times = [sample[k] for k in ('p50_us', 'p95_us', 'p99_us', 'max_us')]
        if sample['n'] != count*n//5 or sorted(times) != times or not all(math.isfinite(t) and t > 0 for t in times):
            raise ValueError('invalid latency')
    usage = row['resources']
    if (not 0 < usage['memory_peak'] <= 512*2**20
            or any(usage['memory_events'][k] for k in ('oom', 'oom_kill'))
            or not 0 < row['active_s'] <= row['wall_s']
            or not math.isclose(row['ops_per_sec'], n / row['active_s'])
            or not math.isclose(usage['cpu_us_per_op'], usage['cpu']['usage_usec'] / n)):
        raise ValueError('resource or timing mismatch')


def main():
    binaries = set()
    for pattern in ('steady', 'burst', 'depart'):
        rows = [json.loads(line) for line in Path(f'mixed-{pattern}.jsonl').read_text().splitlines()]
        for row, arm in zip(rows, (0, 1, 1, 0), strict=True):
            verify(row, pattern, arm, 4000)
            binaries.add(row['binary'])
        print(pattern, driver.report('ordinary', 4, rows))
        print('wall ops/s', [round(median(r['ops']/r['wall_s'] for r in rows if r['arm'] == a)) for a in (0, 1)])
    if len(binaries) != 1:
        raise ValueError('mixed binaries')
    print(binaries.pop())


if __name__ == '__main__':
    main()
