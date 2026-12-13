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
    return stack, dict(project=run.project, run_id=run.run_id, acknowledged=history.acks,
                       log_inode=original_inode,
                       ambiguous_state=state, sha256=hashes)


def verify(root, binary):
    check(re.fullmatch("[a-f0-9]{64}", binary), "invalid candidate digest")
    profiles = {}
    stack = None
    for profile in observer.PROFILES:
        current, summary = inspect_profile(root / profile, profile, binary)
        check(stack is None or stack == current, "different storage stacks")
        stack = current
        for previous in profiles.values():
            check(previous["log_inode"] != summary["log_inode"], "reused data log")
            check(previous["project"] != summary["project"] and previous["run_id"] != summary["run_id"],
                  "reused project or run")
        profiles[profile] = summary
    return dict(status="consistent_requires_manual_review", binary_sha256=binary, profiles=profiles)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("root", type=Path)
    parser.add_argument("--binary-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        result = verify(args.root, args.binary_sha256)
    except (ValueError, OSError, RecursionError, observer.ObserverError):
        print("Incomplete, unsafe or inconsistent evidence. Preserve originals for review.", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
