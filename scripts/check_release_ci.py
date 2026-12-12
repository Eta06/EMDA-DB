"""Check the main push that produced the release commit before signing."""
import json
import sys

REQUIRED = {
    f".github/workflows/{name}.yml"
    for name in ("ci", "apps", "macos", "enospc", "sync-eio", "compound-range-smoke")
}


def failures(response, sha, repo):
    runs = response["workflow_runs"]
    if response["total_count"] != len(runs):
        return ["Incomplete list of main runs"]
    latest = {}
    for run in runs:
        path = run["path"]
        if path not in REQUIRED:
            continue
        if (run["head_sha"] != sha or run["event"] != "push" or run["head_branch"] != "main"
                or run["head_repository"]["full_name"] != repo):
            return [f"{path}: incorrect source"]
        if path not in latest or run["id"] > latest[path]["id"]:
            latest[path] = run
    errors = []
    for path in sorted(REQUIRED):
        if path not in latest:
            errors.append(f"{path}: missing main push check for {sha}")
        else:
            run = latest[path]
            if run["status"] != "completed" or run["conclusion"] != "success":
                errors.append(f"{path}: run {run['id']} {run['status']} {run['conclusion']}")
    return errors


if __name__ == "__main__":
    errors = failures(json.load(sys.stdin), sys.argv[1], sys.argv[2])
    for message in errors:
        print(message, file=sys.stderr)
    sys.exit(int(bool(errors)))
