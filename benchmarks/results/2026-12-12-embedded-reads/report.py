"""Validate the two orders and print one row per fresh process."""
import json
from pathlib import Path


def report(rows):
    expected = []
    for limit, variants in (
        (256, [("store", None), ("sqlite", None), ("economy", None)]),
        (64, [("economy", None), ("sqlite", None), ("economy", 1), ("economy", 0)]),
    ):
        expected.extend((limit, *v) for v in variants + variants[::-1])
    if [(r["memory_limit_mib"], r["engine"], r["cache_override_mib"]) for r in rows] != expected:
        raise ValueError("unexpected run order or incomplete matrix")
    if len({(r["binary_sha256"], r["sqlite"]) for r in rows}) != 1:
        raise ValueError("inconsistent executable or SQLite version")
    print("| MiB | Engine | First p50 / p99 µs | Repeat p50 / p99 µs | Repeat GET/s | Δ anon MiB | RSS MiB | Cgroup peak MiB | Read MiB | CPU ms |")
    print("|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in rows:
        if r["keys"] != 1_000_000 or any(r["memory_events"][k] != "0" for k in ("oom", "oom_kill")):
            raise ValueError("unexpected fixture or OOM")
        first, again = r["passes"]
        if [first["pass"], again["pass"]] != ["first", "repeat"]:
            raise ValueError("invalid order")
        if any(p["verified"] != 20_000 or "status_error" in p["cache"] for p in r["passes"]):
            raise ValueError("missing verification")
        name = r["engine"]
        if r["cache_override_mib"] is not None:
            name += f' ({r["cache_override_mib"]})'
        memory = again["memory"]
        anon = memory["anonymous_kib"] - r["before"]["anonymous_kib"]
        reads = sum(p["read_bytes"] for p in r["passes"])
        cpu = sum(p["cpu_ticks"] for p in r["passes"]) * 1000 / r["ticks_per_s"]
        print(f'| {r["memory_limit_mib"]} | {name} | {first["p50_us"]:.2f} / {first["p99_us"]:.2f} '
              f'| {again["p50_us"]:.2f} / {again["p99_us"]:.2f} | {again["ops_s"]:,.0f} '
              f'| {anon/1024:.2f} | {memory["rss_kib"]/1024:.2f} | {r["cgroup_peak_bytes"]/2**20:.2f} '
              f'| {reads/2**20:.1f} | {cpu:.0f} |')


def maintenance(rows):
    baseline = rows[0]["binary_sha256"]
    candidate = rows[1]["binary_sha256"]
    if baseline == candidate:
        raise ValueError("missing comparison binary")
    expected = [(cap, digest) for cap in (None, 1, 0)
                for digest in (baseline, candidate, candidate, baseline)]
    if [(r["cache_override_mib"], r["binary_sha256"]) for r in rows] != expected:
        raise ValueError("invalid maintenance run order")
    print("| Cache MiB | Build | Open anon MiB | Final RSS MiB | Repeat GET/s | Repeat p99 µs |")
    print("|---:|---|---:|---:|---:|---:|")
    for r in rows:
        if (r["keys"] != 1_000_000 or r["engine"] != "economy" or r["memory_limit_mib"] != 64
                or any(r["memory_events"][k] != "0" for k in ("oom", "oom_kill"))
                or [(p["pass"], p["verified"]) for p in r["passes"]] != [("first", 20000), ("repeat", 20000)]
                or any("status_error" in p["cache"] for p in r["passes"])):
            raise ValueError("invalid maintenance sample")
        cap = r["cache_override_mib"]
        build = "baseline" if r["binary_sha256"] == baseline else "candidate"
        end = r["passes"][1]
        print(f'| {8 if cap is None else cap} | {build} | {r["opened"]["anonymous_kib"]/1024:.2f} '
              f'| {end["memory"]["rss_kib"]/1024:.2f} | {end["ops_s"]:,.0f} | {end["p99_us"]:.0f} |')


if __name__ == "__main__":
    report(list(map(json.loads, Path(__file__).with_name("reads.jsonl").read_text().splitlines())))
    maintenance(list(map(json.loads, Path(__file__).with_name("maintenance.jsonl").read_text().splitlines())))
