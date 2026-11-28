"""Run a bounded series of planned Harbor worker moves."""

import argparse
import json
from pathlib import Path
import sys

from ebs_lifecycle import LifecycleError
from fleet_lifecycle import request_routed_move, valid_id


def load_manifest(path):
    with path.open("rb") as file:
        raw = file.read(32769)
    if len(raw) > 32768:
        raise LifecycleError("Rollout manifest exceeds 32 KiB")
    entries = json.loads(raw)
    if not isinstance(entries, list) or not 1 <= len(entries) <= 64:
        raise LifecycleError("Expected 1 to 64 project moves")
    projects = set()
    controls = set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {"project", "worker", "control"}
                or not valid_id(entry["project"]) or not valid_id(entry["worker"])
                or not isinstance(entry["control"], str)):
            raise LifecycleError("Invalid project move")
        control = Path(entry["control"])
        if (not control.is_absolute() or ".." in control.parts or "\0" in entry["control"]
                or entry["project"] in projects or control in controls):
            raise LifecycleError("Expected distinct projects and private absolute control paths")
        projects.add(entry["project"])
        controls.add(control)
        entry["control"] = control
    return entries


def rollout(entries, timeout, report):
    for entry in entries:
        project = entry["project"]
        try:
            receipt = request_routed_move(entry["control"], project, entry["worker"], timeout)
        except (LifecycleError, OSError, ValueError):
            report({"project": project, "worker": entry["worker"], "result": "unconfirmed"})
            return False
        report({"project": project, "result": "ready", **receipt})
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--control-timeout", type=int, default=120)
    args = parser.parse_args()
    if not 1 <= args.control_timeout <= 900:
        parser.error("control timeout must be between 1 and 900 seconds")
    try:
        entries = load_manifest(args.manifest)
    except (LifecycleError, OSError, ValueError):
        print("Invalid rollout manifest.", file=sys.stderr)
        return 1
    if not rollout(entries, args.control_timeout,
                   lambda event: print(json.dumps(event, sort_keys=True), flush=True)):
        print("Rollout stopped. Inspect the unconfirmed project's durable placement.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
