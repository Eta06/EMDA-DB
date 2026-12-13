"""Recompute the Harbor worker identity comparison from the captured reports."""

import json
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent
ORDER = ("rsa2048", "p256", "mldsa65", "mldsa65", "p256", "rsa2048")


def require(ok, path):
    if not ok:
        raise ValueError(f"unexpected workload or failed verification in {path.name}")


def load(host):
    digest = None
    for number, identity in enumerate(ORDER, 1):
        path = ROOT / f"{host}-{number}-{identity}.json"
        report = json.loads(path.read_text())
        digest = digest or report["binary_sha256"]
        require(report["binary_sha256"] == digest and report["worker_identity"] == identity, path)
        yield path, identity, report


def mac(host):
    trials = {}
    for path, identity, report in load(host):
        require(report["batch_size"] is None and len(report["trials"]) == 16, path)
        for row in report["trials"]:
            harbor = row["arm"].startswith("harbor")
            require(row["verified"] == row["requests"] == 512 and
                    row["relay_accepts"] == (512 if harbor else 0), path)
            trials.setdefault((identity, row["arm"]), []).append(row)
    print("macOS: identity, arm, keys/s, worker CPU us/key, ingress CPU us/key, p99 us")
    for identity in ORDER[:3]:
        for arm in ("direct_session", "direct_single", "harbor_session", "harbor_single"):
            rows = trials[identity, arm]
            if len(rows) != 8:
                raise ValueError("unbalanced macOS trials")
            print(identity, arm, *(round(median(row[k] for row in rows), 2)
                                   for k in ("gets_s", "worker_cpu_us_get", "ingress_cpu_us_get", "p99_us")))


def linux(host):
    trials = {}
    print("Linux: identity, peak MiB across lifetimes, wake max ms, grow/s, churn/s")
    for path, identity, r in load(host):
        require(r["failures"] == [] and r["ingress_identity"] == "rsa2048" and
                r["keys"] == 4099 and r["clients"] == 8 and r["kv_sessions"] and
                r["write_outcomes"] == {"acknowledged": 8198, "refused": 0, "unknown": 0} and
                r["same_name"]["outcomes"] == {"acknowledged": 104, "refused": 0, "unknown": 0} and
                r["verify"]["calls"] == 4099 and not r["verify"]["errors"] and
                r["verify"]["mismatches"] == r["verify"]["not_intended_final"] == 0, path)
        wake = r["auto_wake"]
        require(r["auto_idle"]["cgroup_gone"] and r["auto_idle"]["pid_gone"] and
                wake["ok"] == 8 and wake["exactly_one_new_worker"] and
                wake["pid_before_idle"] != wake["pid_after_wake"], path)
        groups = r["cgroup_before_idle"], r["cgroup_after_verify"]
        for g, pid in zip(groups, [wake["pid_before_idle"], wake["pid_after_wake"]]):
            require(g["max_bytes"] == "67108864" and g["swap_max"] == "0" and
                    g["cpu_max"] == "100000 100000" and g["pid"] == pid and
                    g["oom"] == g["oom_kill"] == 0 and 0 < g["peak_mib"] <= 64, path)
        print(identity, round(max(g["peak_mib"] for g in groups), 2),
              round(wake["timings_ms"]["max"], 2), r["grow"]["ops_per_s"], r["churn"]["ops_per_s"])
        require(len(r["read_trials"]) == 4, path)
        for row, width in zip(r["read_trials"], (1, 16, 16, 1)):
            require(row["max_keys_per_request"] == width and not row["errors"] and
                    row["verified_keys"] == 4099 and row["worker_pid"] == wake["pid_after_wake"] and
                    row["calls"] == (4099 if width == 1 else 259), path)
            trials.setdefault((identity, width), []).append(row)
    print("Linux: identity, max keys/request, keys/s, worker CPU us/key, p50 ms, p99 ms")
    for (identity, width), rows in trials.items():
        print(identity, width, round(median(4099 / t["elapsed_seconds"] for t in rows), 2),
              round(median(t["worker_cpu_usec"] / 4099 for t in rows), 2),
              *(round(median(t[k] for t in rows), 2) for k in ("p50_ms", "p99_ms")))


if __name__ == "__main__":
    for label in ("mac", "macnd"):
        print(label)
        mac(label)
    for label in ("linux", "nodelay"):
        print(label)
        linux(label)
