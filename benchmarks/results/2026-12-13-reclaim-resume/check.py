import hashlib
from pathlib import Path
import statistics
import sys

def oracle():
    h = hashlib.sha256()
    for key in sorted(((n * 0x9E3779B97F4A7C15) % 2**64).to_bytes(8, 'big')
                      + n.to_bytes(8, 'big') for n in range(250000)):
        n = int.from_bytes(key[8:], 'big')
        for block in (key, bytes([n % 251]) * 64):
            h.update(len(block).to_bytes(8, 'little'))
            h.update(block)
    return h.hexdigest()


def check(path):
    expected = oracle()
    isolated = Path(path).name == "isolated.txt"
    if isolated:
        events = Path(path).with_name("isolated-control.txt").read_text().splitlines()
        assert len(events) == 48 * 7
        for i in range(0, len(events), 7):
            assert 0 < int(events[i]) <= 64 * 2**20
            assert events[i+4:i+7] == ["oom 0", "oom_kill 0", "oom_group_kill 0"]
    with open(path) as f:
        def row():
            return dict(field.split('=', 1) for field in next(f).split() if '=' in field)

        def scan():
            r = row()
            assert r['phase'] == 'scan' and r['scanned'] == '250000' and r['sha256'] == expected

        for prefix in ('25000', '250000', '0'):
            if not isolated:
                assert row()['phase'] == 'prepare'
                scan()
            samples = {'A': [], 'B': []}
            for arm in ('BAABABBAABBABAAB' if isolated else 'ABBABAAB'):
                assert row() == dict(prefix=prefix, arm=arm)
                r = row()
                assert r['phase'] == 'reclaim' and r['live_keys'] == '250000'
                samples[arm].append(float(r['seconds']))
                scan()
            a, b = (statistics.median(samples[k]) for k in 'AB')
            wins = sum(y < x for x, y in zip(samples["A"], samples["B"]))
            print(prefix, samples, a, b, round(100 * (b / a - 1), 2), "B wins", wins)
        assert not f.read().strip()


if __name__ == '__main__':
    if not __debug__:
        sys.exit("Use Python without -O")
    for file in sys.argv[1:]:
        check(file)
