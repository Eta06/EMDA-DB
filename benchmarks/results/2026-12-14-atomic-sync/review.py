"""Check all request and sync windows and summarize each deployment."""
import gzip
import json
from pathlib import Path
from statistics import mean, median


def check(condition, detail):
    if not condition:
        raise ValueError(detail)


def summarize(row):
    windows, syncs = row["windows"], row["syncs"]
    check(row["profile"] == "economy" and row["bytes_per_value"] == 4096, "profile")
    check(row["verified"] == 16384 and row["width"] == 16, "readback")
    check(len(windows) == row["requests"] == 1024, "requests")
    check(all(0 <= a < b <= row["wall_ns"] for a,b in windows), "request window")
    check(all(x[1] <= y[0] for x,y in zip(windows, windows[1:])), "overlap")
    check(all(a < b for a,b in syncs), "sync duration")
    check(all(x[1] <= y[0] for x,y in zip(syncs, syncs[1:])), "sync order")
    durations = [b-a for a,b in windows]
    order = sorted(range(len(windows)), key=durations.__getitem__)
    check(durations[order[-11]] / 1000 == row["request_p99_us"], "p99")
    check(durations[order[511]] / 1000 == row["request_p50_us"], "p50")
    check(row["keys_s"] == round(16384e9 / row["wall_ns"], 1), "rate")
    result = dict(keys_s=row["keys_s"], p50=row["request_p50_us"], p99=row["request_p99_us"])
    check(order[-1] == 1016, "unexpected slowest group")
    result["max_ms"] = durations[1016]/1e6
    result["p99_excluding_max"] = durations[order[-12]]/1000
    if row["case"].islower():
        check(not syncs, "control has trace")
        return result
    # Exclude setup, warmup and shutdown. Never discard a crossing event.
    active = [(a,b) for a,b in syncs if b > 0 and a < row["wall_ns"]]
    check(len(active) == len(windows), "sync count")
    wait, rest = [], []
    for (start,stop), (a,b) in zip(windows, active, strict=True):
        check(start <= a < b <= stop, "unmatched sync")
        wait.append(b-a)
        rest.append((a-start) + (stop-b))
    tail = order[-11:]
    def excess(series):
        return (mean(series[i] for i in tail) - mean(series)) / 1000
    check(excess(durations) > 0, "no tail")
    result.update(sync_mean=mean(wait)/1000, rest_mean=mean(rest)/1000,
                  tail_sync=mean(wait[i] for i in tail)/1000,
                  tail_rest=mean(rest[i] for i in tail)/1000,
                  sync_excess_pct=100*excess(wait)/excess(durations),
                  rest_p99=sorted(rest)[-11]/1000)
    result["pre_max_ms"] = (active[1016][0]-windows[1016][0])/1e6
    result["sync_at_max_ms"] = wait[1016]/1e6
    tail = order[-12:-1]
    def residual_excess(series):
        return mean(series[i] for i in tail) - mean(series[:1016]+series[1017:])
    result["sync_excess_no_max_pct"] = 100*residual_excess(wait)/residual_excess(durations)
    return result


def main():
    doc = json.loads(gzip.decompress(Path("results.json.gz").read_bytes()))
    expected = {path: digest for digest,path in
                (line.split() for line in Path("SHA256SUMS").read_text().splitlines())}
    check(doc["servers"] == {"A":expected["baseline"], "B":expected["target/release/emda-server"]}, "server")
    check(doc["sdk_sha256"] == {"A":expected["old/sdk/python/emda_db.py"],
                               "B":expected["sdk/python/emda_db.py"]}, "SDK")
    data = {key: [] for key in "ABab"}
    schedule = [(i,k) for i,order in enumerate(("ABba","BaAb","abBA","bAaB")*2) for k in order]
    for (i,k),row in zip(schedule, doc["results"], strict=True):
        check(row["case"] == k and row["pair"] == i, "order")
        data[k].append(summarize(row))
    for k, rows in data.items():
        print(k, {key:round(median(r[key] for r in rows),2) for key in rows[0]})
    cases = [json.loads(s) for s in Path("boundary.jsonl").read_text().splitlines()]
    for row, (arm, size, groups, pos) in zip(cases, [(arm, *shape) for arm in "AB" for shape in
            [(4096,1024,1017), (3584,1184,1024), (6144,704,680)]], strict=True):
        check((row["arm"], row["size"], row["groups"], row["verified"]) ==
              (arm,size,groups,groups*16), "boundary shape")
        check(row["changes"] == [pos] and row["slowest"] == pos, "publication")
        check(row["before"][1] == 0 and row["after"][1] == 1, "first run")
        if size == 3584:
            check(row["after"][0] < 64<<20 and (pos-1)*16+1 <= 16384 < pos*16+1, "key limit")
        else:
            check(row["before"][0] < 64<<20 < row["after"][0], "byte limit")
    for a,b in ("ab","AB","aA","bB"):
        for key in data[b][0].keys():
            if key not in data[a][0] or key == "sync_excess_pct":
                continue
            ratios = [y[key]/x[key] for x,y in zip(data[a],data[b])]
            print(a,b,key,round((median(ratios)-1)*100,1),"%",sum(r<1 for r in ratios),"lower")


if __name__ == "__main__":
    main()
