"""Check paired Pi interruption evidence offline. Physical events need independent review."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import sys

import durability_observer as observer
from power_cut_capture import parse_capture


def check(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs), "duplicate field")
    return obj


def report(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    check(isinstance(obj, dict), "expected an object")
    return obj


def matches(actual, expected):
    check(actual == expected and all(type(actual[k]) is type(v) for k, v in expected.items()),
          "inconsistent observer report")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def inspect_profile(directory, profile, binary):
    raw = observer.private_bytes(directory / "oracle.log", observer.MAX_ORACLE_BYTES)
    history = observer.read_history(io.BytesIO(raw))
    run = history.run
    check(run.profile == profile and history.acks > 0 and history.stop == "unknown"
          and not history.truncated and raw.endswith(run.event("unknown", history.acks)),
          "expected acknowledged writes followed by a recorded unknown outcome")
    common = dict(project=run.project, profile=profile, run_id=run.run_id,
                  journal_sha256=digest(raw), planned=3 * run.groups, acknowledged=history.acks,
                  stop="unknown", truncated_tail=False)
    if run.atomic:
        common["atomic_batches_acknowledged"] = history.batch_acks
        check(history.batch_acks > 0, "no acknowledged atomic batch")
    boots = []
    stack = None
    hashes = {"oracle.log": digest(raw)}
    for phase, action in (("before", "record"), ("after", "verify")):
        capture_bytes = observer.private_bytes(directory / (phase + ".json"))
        capture = parse_capture(capture_bytes)
        # Profiles have separate logs, but each must survive its own restart.
        inode = capture.pop("log_inode")
        if phase == "before":
            original_inode = inode
        else:
            check(inode == original_inode, "different data log")
        boots.append(capture.pop("boot_id"))
        check(capture["binary_sha256"] == binary and (stack is None or stack == capture),
              "unexpected candidate or storage stack")
        stack = capture
        data = observer.private_bytes(directory / (action + ".json"))
        hashes[phase + ".json"] = digest(capture_bytes)
        hashes[action + ".json"] = digest(data)
        actual = report(data)
        expected = dict(common, action=action, host_capture_sha256=digest(capture_bytes))
        if action == "record":
            expected.update(record_reason="transport")
        else:
            state = actual.get("ambiguous_state")
            check(state in ("before", "after"), "missing recovery decision")
            # Each complete group leaves only keep. A partial group has one or two puts.
            groups, remainder = divmod(history.acks + int(state == "after"), 3)
            live = groups + remainder
            expected.update(journal_digest_pinned=True, ambiguous_state=state,
                            present=live, absent=2 * run.groups - live)
        matches(actual, expected)
    check(boots[0] != boots[1], "unchanged boot ID")
    result = dict(project=run.project, run_id=run.run_id, acknowledged=history.acks,
                  log_inode=original_inode, ambiguous_state=state, sha256=hashes)
    if run.atomic:
        result["atomic_batches_acknowledged"] = common["atomic_batches_acknowledged"]
    return stack, boots, result


def check_second_start(stack, boots, ordinary, current, boot, inode):
    check(stack == current, "different storage stacks")
    check(ordinary["log_inode"] != inode, "reused data log")
    # The first recovery boot may also host the start of trial two.
    check(boot != boots[0], "second trial started on the first trial's original boot")


def receipt(binary, ordinary, before_digest):
    return dict(status="economy_preflight_only", binary_sha256=binary,
                ordinary=ordinary, economy_before_sha256=before_digest)


def verify(root, binary, *, preflight_economy=False, preflight_sha256=None, require_atomic=False):
    check(re.fullmatch("[a-f0-9]{64}", binary), "invalid candidate digest")
    stack, boots, ordinary = inspect_profile(root / "ordinary", "ordinary", binary)
    # Check before issuing a preflight receipt. The final comparison below
    # also requires the economy workload to match the ordinary one.
    if require_atomic:
        check("atomic_batches_acknowledged" in ordinary, "atomic workload required")
    directory = root / "economy"
    if preflight_economy:
        # Never mistake an existing or interrupted run for a fresh trial.
        check({p.name for p in directory.iterdir()} == {"before.json"}, "expected fresh economy capture")
        raw = observer.private_bytes(directory / "before.json")
        current = parse_capture(raw)
        boot = current.pop("boot_id")
        inode = current.pop("log_inode")
        check_second_start(stack, boots, ordinary, current, boot, inode)
        return receipt(binary, ordinary, digest(raw))

    current, second_boots, economy = inspect_profile(directory, "economy", binary)
    check(("atomic_batches_acknowledged" in ordinary) == ("atomic_batches_acknowledged" in economy),
          "different observer workloads")
    check_second_start(stack, boots, ordinary, current, second_boots[0], economy["log_inode"])
    check(second_boots[1] not in boots, "reused recovery boot")
    check(ordinary["project"] != economy["project"] and ordinary["run_id"] != economy["run_id"],
          "reused project or run")
    result = dict(status="consistent_requires_manual_review", binary_sha256=binary,
                  profiles=dict(ordinary=ordinary, economy=economy))
    if preflight_sha256 is not None:
        raw = observer.private_bytes(root / "economy-preflight.json")
        check(digest(raw) == preflight_sha256, "unexpected preflight digest")
        expected = receipt(binary, ordinary, economy["sha256"]["before.json"])
        check(json.dumps(report(raw), sort_keys=True) == json.dumps(expected, sort_keys=True),
              "evidence changed after preflight")
        result["preflight_sha256"] = preflight_sha256
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("root", type=Path)
    parser.add_argument("--binary-sha256", required=True)
    parser.add_argument("--require-atomic", action="store_true",
                        help="require acknowledged atomic KV batches in every completed trial")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight-sha256", help="pin the independent economy-preflight.json digest")
    mode.add_argument("--preflight-economy", action="store_true",
                      help="check completed ordinary trial and fresh economy before.json only")
    args = parser.parse_args(argv)
    try:
        result = verify(args.root, args.binary_sha256, preflight_economy=args.preflight_economy,
                        preflight_sha256=args.preflight_sha256, require_atomic=args.require_atomic)
    except (ValueError, OSError, RecursionError, observer.ObserverError):
        print("Incomplete, unsafe or inconsistent evidence. Preserve originals for review.", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
