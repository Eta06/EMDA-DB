from pathlib import Path
import statistics as st
import json
import sys

for name in sys.argv[1:]:
    rows = [json.loads(line) for line in Path(name).read_text().splitlines()]
    assert len(rows) == 16 and len({r["server"] for r in rows}) == 1
    for clients in (1, 4):
        for profile in ("ordinary", "economy"):
            a = [r for r in rows if r["clients"] == clients and r["profile"] == profile]
            assert [v["traced"] for v in a] == [False, True, True, False]
            assert all(v["verified"] == clients*512 for v in a)
            b = a[1:3]
            baseline = st.mean(v["puts_per_second"] for v in a[::3])
            traced = st.mean(v["puts_per_second"] for v in b)
            print(profile, clients, round(baseline), round(traced),
                  round(100*(traced/baseline-1), 1),
                  [v["fsync"]["calls"] for v in b],
                  round(sum(v["verified"] for v in b)/sum(v["fsync"]["calls"] for v in b), 3),
                  round(100*sum(v["fsync"]["union_us"] for v in b)/sum(v["wall_us"] for v in b),1))
