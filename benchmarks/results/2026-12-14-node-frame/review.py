"""Summarize baseline vs candidate, including the reversed process."""
import json
from pathlib import Path
from statistics import median

def read(name):
    rows = [json.loads(line) for line in Path(name + '.jsonl').read_text().splitlines()]
    assert len(rows) == 80
    return rows

control, forward, reverse = map(read, ('aa', 'ab', 'ba'))
for start in range(0, 80, 20):
    groups = [data[start:start+20] for data in (control, forward, reverse)]
    assert len({(r['prefix'], r['count'], r['bytes'], r['frame_bytes'], r['sha256'], r['reps'])
                for group in groups for r in group}) == 1
    for group in groups:
        assert ''.join(r['arm'] for r in group) == 'ABBA' * 5
    sample = groups[0][0]
    print(sample['prefix'], sample['count'], sample['bytes'], sample['frame_bytes'])
    for metric in ('us', 'cpu_us'):
        def pairs(group):
            for i in range(0, len(group), 2):
                yield tuple(next(r[metric] for r in group[i:i+2] if r['arm'] == arm)
                            for arm in 'AB')
        trials = list(pairs(groups[1])) + [(b, a) for a, b in pairs(groups[2])]
        a, b = map(median, zip(*trials))
        print(metric, round(a, 3), round(b, 3), round(100*(b/a-1), 1),
              sum(y < x for x, y in trials), 'control', *map(median, zip(*pairs(groups[0]))))
