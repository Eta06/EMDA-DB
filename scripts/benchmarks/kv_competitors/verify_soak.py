#!/usr/bin/env python3
"""Offline verifier for paired ordinary and economy endurance soak reports."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import sys

MIB = 1 << 20
MIN_SECONDS = 3600
MAX_SAMPLE_GAP_SECONDS = 30  # three nominal sampling periods
KINDS = ("kv", "document", "sql")
LANES = tuple(f"{kind}_{worker}" for worker in (0, 1) for kind in KINDS)
CRUD_ACTIONS = ("read", "insert", "update", "delete")
ALLOWED_ACTIONS = frozenset((*CRUD_ACTIONS, "busy"))
BUCKET_KEYS = frozenset(("count", "p50_us", "p99_us", "max_us"))
VERIFY_KEYS = frozenset(("verified", "missing", "model_sha256"))
RECLAIM_KEYS = frozenset(("old_bytes", "new_bound_bytes", "new_bytes", "live_keys", "folded_runs"))
HISTORY_KEYS = frozenset(("seconds", "peak", "anon", "file", "kernel"))
RUNTIME_KEYS = ("server_runtime", "server_runtime_image", "server_version")
REPORT_KEYS = frozenset((*RUNTIME_KEYS, "profile", "binary", "memory_mib", "arenas", "keys",
                         "cycles", "interval", "atomic_probe", "reclaim_wait_ms",
                         "admission_wait_ms", "load", "restart"))
EXPECTED_MEMORY_MIB = {"ordinary": 512, "economy": 64}
SHA256_RE = re.compile(r"[0-9a-f]{64}")
UINT_RE = re.compile(r"[0-9]+")
VERSION_RE = re.compile(r"emda-server [0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def is_int(value):
    return type(value) is int


def is_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def is_sha256(value):
    return isinstance(value, str) and bool(SHA256_RE.fullmatch(value))


def _no_duplicate_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def _reject_constant(token):
    raise ValueError(f"invalid JSON constant: {token}")


def load_report(path):
    text = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: invalid JSON: {error}") from error
    require(isinstance(data, dict), f"{path}: report root must be a JSON object")
    return data


def parse_uint(value, label):
    require(isinstance(value, str) and bool(UINT_RE.fullmatch(value)), f"invalid {label}")
    return int(value)


def parse_kv_ints(text, label):
    require(isinstance(text, str) and bool(text.strip()), f"missing {label}")
    result = {}
    for line in text.splitlines():
        parts = line.split()
        require(len(parts) == 2 and bool(UINT_RE.fullmatch(parts[1])), f"malformed {label} line")
        key, raw = parts
        require(key not in result, f"duplicate key {key} in {label}")
        result[key] = int(raw)
    return result


def check_runtime(report, name):
    present = [key for key in RUNTIME_KEYS if key in report]
    if not present:
        return None
    require(len(present) == len(RUNTIME_KEYS), f"{name}: incomplete runtime metadata")
    runtime, image, version = (report[key] for key in RUNTIME_KEYS)
    require(runtime in ("debian", "python"), f"{name}: invalid server_runtime")
    require(isinstance(image, str) and bool(re.fullmatch(rf"{runtime}@sha256:[0-9a-f]{{64}}", image)),
            f"{name}: invalid server_runtime_image")
    require(isinstance(version, str) and bool(VERSION_RE.fullmatch(version)),
            f"{name}: invalid server_version")
    return runtime, image, version


def check_verification(result, keys, label):
    require(isinstance(result, dict), f"{label}: missing result object")
    for field in VERIFY_KEYS:
        require(field in result, f"{label}: missing {field}")
    digest = result["model_sha256"]
    verified = result["verified"]
    missing = result["missing"]
    require(is_sha256(digest), f"{label}: invalid model_sha256")
    require(is_int(verified) and verified == 3 * keys, f"{label}: verified must equal {3 * keys}")
    require(isinstance(missing, dict) and set(missing) == set(KINDS),
            f"{label}: missing counts must cover {', '.join(KINDS)}")
    for kind in KINDS:
        count = missing[kind]
        require(is_int(count) and 0 <= count <= keys, f"{label}: invalid missing count for {kind}")
    return digest, verified, dict(missing)


def check_cgroup(cgroup, memory_mib, label):
    require(isinstance(cgroup, dict), f"{label}: missing cgroup object")
    for field in ("cpu.stat", "memory.peak", "memory.stat", "memory.events", "io.stat"):
        require(field in cgroup, f"{label}: missing cgroup {field}")
    require(isinstance(cgroup["io.stat"], str), f"{label}: invalid cgroup io.stat")

    cpu = parse_kv_ints(cgroup["cpu.stat"], f"{label} cpu.stat")
    require("usage_usec" in cpu and cpu["usage_usec"] > 0, f"{label}: missing positive cpu usage_usec")

    peak = parse_uint(cgroup["memory.peak"], f"{label} memory.peak")
    require(0 < peak <= memory_mib * MIB, f"{label}: memory.peak out of bounds for {memory_mib} MiB limit")

    mem_stat = parse_kv_ints(cgroup["memory.stat"], f"{label} memory.stat")
    for field in ("anon", "file", "kernel"):
        require(field in mem_stat, f"{label}: missing {field} in memory.stat")

    events = parse_kv_ints(cgroup["memory.events"], f"{label} memory.events")
    require("oom" in events and "oom_kill" in events, f"{label}: missing oom counters in memory.events")
    oom_total = events["oom"] + events["oom_kill"] + events.get("oom_group_kill", 0)
    require(oom_total == 0, f"{label}: non-zero OOM events: {events}")
    return peak, oom_total


def check_history(history, peak_limit, *, require_non_empty, label):
    require(isinstance(history, list), f"{label}: history must be a list")
    if require_non_empty:
        require(len(history) > 0, f"{label}: history must not be empty")
    prev_seconds = None
    prev_peak = 0
    max_anon = 0
    max_file = 0
    max_kernel = 0
    for idx, sample in enumerate(history):
        require(isinstance(sample, dict) and set(sample) == HISTORY_KEYS,
                f"{label}: malformed history sample at {idx}")
        seconds = sample["seconds"]
        require(is_number(seconds) and seconds > 0, f"{label}: invalid history seconds at {idx}")
        if prev_seconds is not None:
            require(seconds > prev_seconds, f"{label}: non-increasing history timestamp at {idx}")
        prev_seconds = seconds
        for field in ("peak", "anon", "file", "kernel"):
            require(is_int(sample[field]) and sample[field] >= 0,
                    f"{label}: invalid history {field} at {idx}")
        require(0 < sample["peak"] <= peak_limit and sample["peak"] >= prev_peak,
                f"{label}: inconsistent history peak at {idx}")
        prev_peak = sample["peak"]
        max_anon = max(max_anon, sample["anon"])
        max_file = max(max_file, sample["file"])
        max_kernel = max(max_kernel, sample["kernel"])
    return max_anon, max_file, max_kernel


def check_workers(workers, label):
    require(isinstance(workers, dict) and set(workers) == set(LANES),
            f"{label}: workers must contain exactly the six lanes")
    reads = writes = busy = 0
    for lane in LANES:
        ops = workers[lane]
        require(isinstance(ops, dict), f"{label}: lane {lane} must be an object")
        require(set(CRUD_ACTIONS).issubset(ops), f"{label}: lane {lane} missing CRUD operations")
        require(set(ops).issubset(ALLOWED_ACTIONS), f"{label}: lane {lane} has unknown operation")
        for action, bucket in ops.items():
            require(isinstance(bucket, dict) and set(bucket) == BUCKET_KEYS,
                    f"{label}: lane {lane} {action} bucket malformed")
            require(all(is_int(bucket[k]) for k in BUCKET_KEYS),
                    f"{label}: lane {lane} {action} bucket values must be integers")
            require(bucket["count"] > 0, f"{label}: lane {lane} {action} count must be positive")
            require(0 <= bucket["p50_us"] <= bucket["p99_us"] <= bucket["max_us"],
                    f"{label}: lane {lane} {action} latency percentiles invalid")
        reads += ops["read"]["count"]
        writes += ops["insert"]["count"] + ops["update"]["count"] + ops["delete"]["count"]
        if "busy" in ops:
            busy += ops["busy"]["count"]
    return reads, writes, busy


def workload_summary(workers, keys, missing, elapsed):
    """Each lane starts full and owns disjoint even or odd positions."""
    result = {}
    for kind in KINDS:
        completed = busy = absent = worst_p99 = 0
        for parity in (0, 1):
            lane = workers[f"{kind}_{parity}"]
            removed = lane["delete"]["count"] - lane["insert"]["count"]
            require(0 <= removed <= (keys + 1 - parity) // 2,
                    f"{kind}_{parity}: impossible net deletes")
            absent += removed
            busy += lane.get("busy", {}).get("count", 0)
            for action in CRUD_ACTIONS:
                completed += lane[action]["count"]
                worst_p99 = max(worst_p99, lane[action]["p99_us"])
        require(absent == missing[kind], f"{kind}: net deletes disagree with missing positions")
        result[kind] = {
            "completed": completed,
            "completed_per_second": round(completed / elapsed, 2),
            "busy": busy,
            "busy_percent": round(100 * busy / (busy + completed), 5),
            "worst_success_bucket_p99_us": worst_p99,
        }
    return result


def load_cost(cgroup, completed, writes):
    """Normalize whole load-container counters, keeping device layers separate."""
    cpu = parse_kv_ints(cgroup["cpu.stat"], "cpu.stat")["usage_usec"]
    devices = {}
    for line in cgroup["io.stat"].splitlines():
        parts = line.split()
        require(len(parts) > 1 and re.fullmatch(r"[0-9]+:[0-9]+", parts[0]),
                "invalid io.stat device")
        device = parts[0]
        require(device not in devices, "duplicate io.stat device")
        fields = {}
        for pair in parts[1:]:
            key, _, raw = pair.partition("=")
            require(key and key not in fields, "invalid or duplicate io.stat counter")
            fields[key] = parse_uint(raw, "io.stat counter")
        require({"rbytes", "wbytes"} <= fields.keys(), "missing io.stat byte counters")
        devices[device] = {
            "read_bytes": fields["rbytes"],
            "written_bytes": fields["wbytes"],
            "written_bytes_per_acknowledged_write": round(fields["wbytes"] / writes, 2),
        }
    return {
        "cpu_usec": cpu,
        "cpu_usec_per_completion": round(cpu / completed, 2),
        "io_by_device": devices,
    }


def check_admission(load, profile, wait):
    """Reconcile refusal counters with a fresh, single-project soak server."""
    info = load.get("economy_admission")
    require(profile == "economy" and isinstance(info, dict), "missing or unexpected economy_admission")
    require(set(info) == {"wait_ms", "statement", "transaction", "sql_storage_busy"},
            "unexpected economy_admission counters")
    expected = 50 if wait is None else wait
    require(is_int(expected) and 1 <= expected <= 500 and is_int(info.get("wait_ms"))
            and info["wait_ms"] == expected, "incorrect admission_wait_ms")
    refused = {}
    for queue in ("statement", "transaction"):
        counts = info.get(queue)
        require(isinstance(counts, dict) and set(counts) == {"full", "expired", "deadline"}
                and all(is_int(v) and v >= 0 for v in counts.values()) and counts["deadline"] == 0,
                f"invalid {queue} counters or timed-out request")
        refused[queue] = counts["full"] + counts["expired"]
    storage = info.get("sql_storage_busy")
    require(is_int(storage) and storage >= 0, "invalid sql_storage_busy")
    workers = load.get("workers")
    check_workers(workers, "admission")
    busy = {kind: sum(ops.get("busy", {}).get("count", 0) for lane, ops in workers.items()
                      if lane.startswith(kind + "_")) for kind in ("sql", "document")}
    sql = storage + refused["statement"]
    require(sql <= busy["sql"] and sql + refused["transaction"] <= busy["sql"] + busy["document"],
            "admission refusals exceed observed busy replies")
    return info


def check_reclaims(reclaims, profile, cycles, label):
    require(isinstance(reclaims, list), f"{label}: reclaims must be a list")
    if profile == "ordinary":
        require(len(reclaims) == 0, f"{label}: ordinary run must not include economy reclaims")
        return 0, None, None
    require(len(reclaims) == cycles,
            f"{label}: economy reclaims count {len(reclaims)} != cycles {cycles}")
    durations = []
    for idx, entry in enumerate(reclaims):
        require(isinstance(entry, dict) and set(entry) == {"seconds", "result"},
                f"{label}: malformed reclaim entry at {idx}")
        seconds = entry["seconds"]
        require(is_number(seconds) and seconds > 0, f"{label}: invalid reclaim seconds at {idx}")
        durations.append(seconds)
        result = entry["result"]
        require(isinstance(result, dict) and set(result) == RECLAIM_KEYS,
                f"{label}: malformed reclaim result at {idx}")
        require(all(is_int(result[k]) and result[k] >= 0 for k in RECLAIM_KEYS),
                f"{label}: invalid reclaim counters at {idx}")
        require(result["old_bytes"] > 0 and result["new_bytes"] > 0,
                f"{label}: reclaim byte counts must be positive at {idx}")
        require(result["new_bytes"] <= result["new_bound_bytes"],
                f"{label}: reclaim new_bytes exceeded new_bound_bytes at {idx}")
    return len(reclaims), round(statistics.median(durations) * 1000, 2), round(max(durations) * 1000, 2)


def check_timeline(load):
    """Match every recorded maximum and reclaim to the same monotonic clock."""
    timeline = load["timeline_ns"]
    require(isinstance(timeline, dict) and set(timeline) == {"maxima", "reclaims"},
            "invalid timing evidence")
    end = round(load["elapsed_seconds"] * 1_000_000_000)

    def bounds(span):
        require(isinstance(span, list) and len(span) == 2 and all(is_int(n) for n in span)
                and span[0] >= 0 and span[1] > 0 and sum(span) <= end, "invalid timing span")
        return span[0], sum(span)

    windows = timeline["reclaims"]
    require(isinstance(windows, list) and len(windows) == len(load["reclaims"]),
            "missing reclaim timings")
    intervals = []
    for span, phase in zip(windows, load["reclaims"]):
        start, stop = bounds(span)
        require((not intervals or start >= intervals[-1][1])
                and (stop - start) / 1e9 == phase["seconds"], "inconsistent reclaim timing")
        intervals.append((start, stop))

    maxima = timeline["maxima"]
    require(isinstance(maxima, dict) and maxima.keys() == load["workers"].keys(),
            "missing worker timings")
    overlaps = {}
    for lane, ops in load["workers"].items():
        times = maxima[lane]
        require(isinstance(times, dict) and times.keys() == ops.keys(), "missing action timings")
        previous = 0
        for start, stop, action in sorted((*bounds(span), op) for op, span in times.items()):
            require(start >= previous and (stop - start) // 1000 == ops[action]["max_us"],
                    "inconsistent worker timing")
            previous = stop
            if any(start < b and stop > a for a, b in intervals):
                overlaps.setdefault(lane, []).append(action)
    return overlaps


def check_atomic(report):
    load, restart = (report[phase]["result"] for phase in ("load", "restart"))
    if "atomic_probe" not in report:
        require(all("atomic_cycles" not in r and "atomic_final" not in r for r in (load, restart)),
                "undeclared atomic result")
        return False
    require(report["atomic_probe"] is True, "invalid atomic mode")
    cycles = report.get("cycles")
    require(is_int(cycles) and 1 <= cycles <= 120, "invalid atomic cycle count")
    samples = load.get("atomic_cycles")
    require(isinstance(samples, list) and len(samples) == cycles and "atomic_cycles" not in restart,
            "incomplete atomic cycles")
    for cycle, pair in enumerate(samples, 1):
        digest = hashlib.sha256()
        for i in range(64):
            digest.update(hashlib.shake_256(f"{cycle}/probe/{i:02}".encode()).digest(1024))
        expected = digest.hexdigest()
        require(pair == [expected, expected], f"atomic cycle {cycle} mismatch")
    require(load.get("atomic_final") == restart.get("atomic_final") == expected,
            "atomic restart mismatch")
    return True


def verify_single(report, profile, binary_sha256):
    require(isinstance(report, dict), f"{profile}: report must be an object")
    require(report.keys() <= REPORT_KEYS, f"{profile}: unexpected report fields")
    require(report.get("profile") == profile, f"{profile}: unexpected profile")
    require(is_sha256(report.get("binary")) and report["binary"] == binary_sha256,
            f"{profile}: binary digest does not match --binary-sha256")

    memory_mib = report.get("memory_mib")
    expected_mib = EXPECTED_MEMORY_MIB[profile]
    require(is_int(memory_mib) and memory_mib == expected_mib,
            f"{profile}: memory_mib must be {expected_mib}")

    require("arenas" in report, f"{profile}: missing arenas")
    arenas = report["arenas"]
    if profile == "economy":
        require(is_int(arenas) and arenas == 2, "economy: arenas must be 2")
    else:
        require(arenas is None or (is_int(arenas) and arenas in (1, 2)),
                "ordinary: arenas must be null, 1, or 2")

    if "reclaim_wait_ms" in report:
        wait = report["reclaim_wait_ms"]
        require(profile == "economy" and is_int(wait) and 0 <= wait <= 500,
                f"{profile}: invalid reclaim_wait_ms")

    if "admission_wait_ms" in report:
        require(is_int(report["admission_wait_ms"]), "invalid admission_wait_ms")

    runtime = check_runtime(report, profile)

    keys = report.get("keys")
    cycles = report.get("cycles")
    interval = report.get("interval")
    require(is_int(keys) and 8 <= keys <= 16384, f"{profile}: expected 8–16384 keys")
    require(is_int(cycles) and 1 <= cycles <= 120, f"{profile}: expected 1–120 cycles")
    require(is_int(interval) and 1 <= interval <= 60, f"{profile}: expected interval of 1–60 seconds")
    require(cycles * interval >= MIN_SECONDS,
            f"{profile}: scheduled duration {cycles * interval}s is below {MIN_SECONDS}s")

    load = report.get("load")
    restart = report.get("restart")
    require(isinstance(load, dict), f"{profile}: missing load phase")
    require(isinstance(restart, dict), f"{profile}: missing restart phase")

    for phase, data in (("load", load), ("restart", restart)):
        require(set(data) == {"result", "cgroup", "history"}, f"{profile}.{phase}: invalid phase fields")

    load_res = load.get("result")
    restart_res = restart.get("result")
    load_verify = check_verification(load_res, keys, f"{profile}.load")
    restart_verify = check_verification(restart_res, keys, f"{profile}.restart")
    atomic = check_atomic(report)
    expected_keys = VERIFY_KEYS | ({"atomic_final"} if atomic else set())
    # New outcome counters need explicit handling before a run can qualify.
    load_keys = expected_keys | {"workers", "reclaims", "elapsed_seconds"}
    if atomic:
        load_keys |= {"atomic_cycles"}
    if "timeline_ns" in load_res:
        load_keys |= {"timeline_ns"}
    if "economy_admission" in load_res:
        load_keys |= {"economy_admission"}
    require(set(load_res) == load_keys, f"{profile}.load: unexpected keys in result")
    require(set(restart_res) == expected_keys, f"{profile}.restart: unexpected keys in result")
    require(load_verify == restart_verify,
            f"{profile}: load and restart verification disagree")

    elapsed = load_res.get("elapsed_seconds")
    require(is_number(elapsed) and elapsed >= cycles * interval,
            f"{profile}: elapsed_seconds must be >= {cycles * interval}")

    reads, writes, busy = check_workers(load_res.get("workers"), f"{profile}.load")
    if "admission_wait_ms" in report or "economy_admission" in load_res:
        check_admission(load_res, profile, report.get("admission_wait_ms"))
    reclaim_count, reclaim_median_ms, reclaim_max_ms = check_reclaims(
        load_res.get("reclaims"), profile, cycles, f"{profile}.load")

    require(elapsed >= cycles * interval + math.fsum(r["seconds"] for r in load_res["reclaims"]),
            f"{profile}: elapsed_seconds excludes scheduled time or reclaims")
    load_peak, load_oom = check_cgroup(load.get("cgroup"), memory_mib, f"{profile}.load")
    restart_peak, restart_oom = check_cgroup(restart.get("cgroup"), memory_mib, f"{profile}.restart")

    max_anon, max_file, max_kernel = check_history(
        load.get("history"), load_peak, require_non_empty=True, label=f"{profile}.load")
    check_history(
        restart.get("history"), restart_peak, require_non_empty=False, label=f"{profile}.restart")

    # Sampling starts before seeding and ends after model verification.
    # The timed load is therefore a lower bound on the required coverage.
    previous = 0
    for sample in load["history"]:
        require(sample["seconds"] - previous <= MAX_SAMPLE_GAP_SECONDS,
                f"{profile}: gap in load history")
        previous = sample["seconds"]
    require(elapsed - previous <= MAX_SAMPLE_GAP_SECONDS,
            f"{profile}: load history ends too early")

    summary = {
        "elapsed_seconds": round(float(elapsed), 2),
        "memory_mib": memory_mib,
        "verified": load_verify[1],
        "reads": reads,
        "writes": writes,
        "busy": busy,
        "by_kind": workload_summary(load_res["workers"], keys, load_verify[2], elapsed),
        "load_cost": load_cost(load["cgroup"], reads + writes, writes),
        "reclaims": reclaim_count,
        "oom_events": load_oom + restart_oom,
        "memory": {
            "load_peak_bytes": load_peak,
            "load_peak_mib": round(load_peak / MIB, 2),
            "restart_peak_bytes": restart_peak,
            "restart_peak_mib": round(restart_peak / MIB, 2),
            "max_anon_bytes": max_anon,
            "max_anon_mib": round(max_anon / MIB, 2),
            "max_file_bytes": max_file,
            "max_file_mib": round(max_file / MIB, 2),
            "max_kernel_bytes": max_kernel,
            "max_kernel_mib": round(max_kernel / MIB, 2),
        },
    }
    if "timeline_ns" in load_res:
        summary["maxima_overlapping_reclaim"] = check_timeline(load_res)
    if atomic:
        summary["atomic_probe"] = dict(batches=cycles, width=64, bytes_per_value=1024,
                                       verified_reads=2 * cycles + 2)
    if profile == "economy":
        if "reclaim_wait_ms" in report:
            summary["reclaim_wait_ms"] = report["reclaim_wait_ms"]
        if "economy_admission" in load_res:
            summary["economy_admission"] = load_res["economy_admission"]
        summary["reclaim_median_ms"] = reclaim_median_ms
        summary["reclaim_max_ms"] = reclaim_max_ms
    return summary, (keys, cycles, interval), runtime


def verify_pair(first, second, binary_sha256):
    require(is_sha256(binary_sha256), "--binary-sha256 must be a 64-character lowercase hex digest")
    require(isinstance(first, dict) and isinstance(second, dict), "reports must be JSON objects")
    by_profile = {}
    for report in (first, second):
        profile = report.get("profile")
        require(profile in ("ordinary", "economy"), "each report must have profile 'ordinary' or 'economy'")
        require(profile not in by_profile, f"duplicate profile: {profile}")
        by_profile[profile] = report

    ordinary_summary, ordinary_cfg, ordinary_runtime = verify_single(
        by_profile["ordinary"], "ordinary", binary_sha256)
    economy_summary, economy_cfg, economy_runtime = verify_single(
        by_profile["economy"], "economy", binary_sha256)

    require(("maxima_overlapping_reclaim" in ordinary_summary) == ("maxima_overlapping_reclaim" in economy_summary),
            "timing modes do not match")
    require(ordinary_summary.get("atomic_probe") == economy_summary.get("atomic_probe"),
            "atomic probes do not match")
    require(ordinary_cfg == economy_cfg, "ordinary and economy keys/cycles/interval do not match")
    require(ordinary_runtime == economy_runtime, "ordinary and economy server runtimes do not match")

    keys, cycles, interval = ordinary_cfg
    return {
        "binary_sha256": binary_sha256,
        "keys": keys,
        "cycles": cycles,
        "interval": interval,
        "ordinary": ordinary_summary,
        "economy": economy_summary,
    }


def verify_files(first_path, second_path, binary_sha256):
    return verify_pair(load_report(first_path), load_report(second_path), binary_sha256)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs=2, type=Path, metavar="REPORT",
                        help="paired ordinary and economy soak report JSON files")
    parser.add_argument("--require-atomic-probe", action="store_true",
                        help="reject legacy reports without per-cycle 64-key checks")
    parser.add_argument("--binary-sha256", required=True,
                        help="expected 64-character lowercase hex SHA-256 of the EMDA binary")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        summary = verify_files(args.reports[0], args.reports[1], args.binary_sha256)
        if args.require_atomic_probe:
            require("atomic_probe" in summary["ordinary"], "missing required atomic probes")
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
