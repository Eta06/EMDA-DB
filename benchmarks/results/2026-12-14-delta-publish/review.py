"""Validate each matched pair and reconstruct the latency table."""
import gzip
import json
from statistics import median
from pathlib import Path


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def review(doc, pressure=False, small=False):
    check(doc['servers']['A'] != doc['servers']['B'], 'identical servers')
    check(doc['sdk_sha256']['A'] == doc['sdk_sha256']['B'], 'different client')
    cases = [(i,arm) for i in range(4 if pressure or small else 8) for arm in ('AB' if (i%4 in (0,3)) != pressure else 'BA')]
    arms = {'A': [], 'B': []}
    for row,(i,arm) in zip(doc['results'], cases, strict=True):
        check((row['pair'],row['arm']) == (i,arm), 'order')
        check((row['verified'],row['requests'],row['width'],row['bytes_per_value'],row['profile'])
              == (16384,1024,16,64 if small else 4096,'economy'), 'trial shape')
        times = row['commit_ns']
        check(len(times) == 1024 and min(times) > 0 and sum(times) <= row['wall_ns'], 'elapsed')
        check(row['keys_s'] == round(16384e9/row['wall_ns'],1), 'rate')
        check(0 < row['publish_cpu'] < row['cpu_ns'], 'CPU')
        arms[arm].append(dict(publish_ms=times[1023 if small else 1016]/1e6, peak_ms=max(times)/1e6,
                              publish_cpu_ms=row['publish_cpu']/1e6,
                              other_cpu_ms=(row['cpu_ns']-row['publish_cpu'])/1e6,
                              server_cpu_ms=row['cpu_ns']/1e6, keys_s=row['keys_s'],
                              p50_us=sorted(times)[511]/1000, p99_us=sorted(times)[-11]/1000,
                              peak_MiB=row['server_peak_kib']/1024))
    for field in arms['A'][0]:
        a,b = [[r[field] for r in arms[k]] for k in 'AB']
        print(field, round(median(a),2), round(median(b),2),
              round((median(b)/median(a)-1)*100,1), sum(y<x for x,y in zip(a,b)), 'lower')


if __name__ == '__main__':
    review(json.loads(gzip.decompress(Path('result.json.gz').read_bytes())))
    low = json.loads(gzip.decompress(Path('low.json.gz').read_bytes()))
    hashes = {path: sha for sha, path in (line.split() for line in Path('SHA256SUMS').read_text().splitlines())}
    extra = {}
    if Path('small.sha256').exists():
        for mode in ('sequential', 'shuffled'):
            extra[mode] = json.loads(gzip.decompress(Path(mode + '.json.gz').read_bytes()))
    for series in (low, json.loads(gzip.decompress(Path('result.json.gz').read_bytes())), *extra.values()):
        check(series['servers']==dict(A=hashes['baseline'], B=hashes['target/release/emda-server']), 'server digest')
        check(series['sdk_sha256']['A'] == hashes['sdk/python/emda_db.py'], 'client digest')
    print('64 MiB combined pressure control')
    check(all(int(low['memory_events'][k]) == 0 for k in ('oom','oom_kill')), 'oom')
    review(low, pressure=True)
    for mode, series in extra.items():
        print('64-byte values', mode)
        review(series, small=True)
