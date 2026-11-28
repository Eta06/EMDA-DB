"""Retain and restore authenticated project checkpoints from two live followers."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from ebs_lifecycle import LifecycleError, lock_volume
from fleet_lifecycle import valid_id
from operator_metrics import checkpoint_metrics, publish_metrics
from replica_follower import Follower, load_upstream, remote_fetch


ENTRY = re.compile(r"(?P<pending>\.pending-)?(?P<timestamp>[0-9]{20})")
MEMBERS = ("data", "sql")


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Catalog:
    def __init__(self, root, call):
        self.root = root
        self.call = call

    def entries(self):
        published = []
        pending = None
        for path in self.root.iterdir():
            match = ENTRY.fullmatch(path.name)
            if match is None:
                continue
            if path.is_symlink() or not path.is_dir():
                raise LifecycleError("Invalid checkpoint catalog entry")
            timestamp = int(match["timestamp"])
            if match["pending"]:
                if pending is not None:
                    raise LifecycleError("Multiple pending project checkpoints")
                pending = timestamp, path
            else:
                published.append((timestamp, path))
        return sorted(published), pending

    def prune(self, published, keep):
        retired = self.root / ".retired"
        if retired.exists():
            shutil.rmtree(retired)
            sync_directory(self.root)
        for _, path in published[:-keep]:
            path.rename(retired)
            sync_directory(self.root)
            shutil.rmtree(retired)
            sync_directory(self.root)

    def offsets(self, path, guard):
        values = json.loads(self.call("encrypted-project-checkpoint-info", path, guard=guard))
        return tuple(values[f"{member}_log_bytes"] for member in MEMBERS)

    def capture(self, fetch, after, guard):
        stage = self.root / ".capture"
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(mode=0o700)
        try:
            if not fetch(0, stage / "manifest", 4096, guard):
                return None
            timestamp = time.time_ns()
            if timestamp <= after:
                raise LifecycleError("Checkpoint receiver clock has not advanced")
            self.offsets(stage, guard)
            path = self.root / f".pending-{timestamp:020}"
            stage.rename(path)
            sync_directory(self.root)
            return timestamp, path
        finally:
            if stage.exists():
                shutil.rmtree(stage)

    def tick(self, followers, fetch, keep, scan_cap):
        data, sql = followers
        with lock_volume(self.root, "catalog") as guard:
            sync_directory(self.root)
            published, pending = self.entries()
            self.prune(published, keep)
            latest = published[-1][0] if published else 0
            if pending is None:
                pending = self.capture(fetch, latest, guard)
                if pending is None:
                    return {"status": "upstream_idle"}
            timestamp, path = pending
            if timestamp <= latest:
                raise LifecycleError("Pending checkpoint predates the latest retained checkpoint")
            offsets = self.offsets(path, guard)
            for member in MEMBERS:
                (path / f"{member}.emda").unlink(missing_ok=True)
            with ExitStack() as locks:
                for follower in (data, sql):
                    locks.enter_context(lock_volume(follower.root, "follower"))
                cursors = [data.read_cursor(), sql.read_cursor()]
                if any(cursor["end"] < boundary for cursor, boundary in zip(cursors, offsets)):
                    return {"status": "waiting", "observed_at_ns": timestamp}
                for member, follower, cursor in zip(MEMBERS, (data, sql), cursors):
                    os.link(follower.archive(cursor["slot"]), path / f"{member}.emda",
                            follow_symlinks=False)
            self.call("encrypted-project-checkpoint-verify", path, scan_cap, guard=guard)
            sync_directory(path)
            destination = self.root / f"{timestamp:020}"
            path.rename(destination)
            sync_directory(self.root)
            published, _ = self.entries()
            self.prune(published, keep)
            return {"status": "retained", "observed_at_ns": timestamp}

    def restore(self, at, destination, store_key, log_cap, scan_cap):
        with lock_volume(self.root, "catalog") as guard:
            sync_directory(self.root)
            published, _ = self.entries()
            selected = next(((timestamp, path) for timestamp, path in reversed(published)
                             if timestamp <= at), None)
            if selected is None:
                raise LifecycleError("No retained checkpoint at or before the requested time")
            timestamp, path = selected
            self.call("encrypted-project-replica-restore-at", path / "data.emda",
                      path / "sql.emda", path, destination, store_key, log_cap, scan_cap, guard=guard)
            return {"observed_at_ns": timestamp}

    def status(self, followers, max_age_ns, scan_cap=None):
        data, sql = followers
        with lock_volume(self.root, "catalog") as guard:
            sync_directory(self.root)
            published, pending = self.entries()
            latest = published[-1] if published else None
            target = pending or latest
            offsets = self.offsets(target[1], guard) if target else (None, None)
            with ExitStack() as locks:
                for follower in (data, sql):
                    locks.enter_context(lock_volume(follower.root, "follower"))
                ends = [data.read_cursor()["end"], sql.read_cursor()["end"]]
            if scan_cap is not None and latest:
                self.call("encrypted-project-checkpoint-verify", latest[1], scan_cap, guard=guard)
            now = time.time_ns()
            age = now - latest[0] if latest else None
            if age is None:
                state = "no_recovery_point"
            elif age < 0 or (target and target[0] > now):
                state = "clock_regressed"
            elif age > max_age_ns:
                state = "recovery_point_stale"
            else:
                state = "ready"
            stats = os.statvfs(self.root)
            return {
                "status": state,
                "retained": len(published),
                "latest_observed_at_ns": latest[0] if latest else None,
                "latest_age_ns": age,
                "pending_observed_at_ns": pending[0] if pending else None,
                "available_bytes": stats.f_bavail * stats.f_frsize,
                "followers": {
                    member: {
                        "confirmed_log_bytes": end,
                        "target_log_bytes": offset,
                        "bytes_behind_target": max(0, offset - end) if offset is not None else None,
                    }
                    for member, end, offset in zip(MEMBERS, ends, offsets)
                },
            }


def operator(binary, key, timeout):
    binary = binary.absolute()
    key = key.absolute()

    def call(command, *args, guard):
        args = list(args)
        args.insert(4 if command == "encrypted-project-replica-restore-at" else 1, key)
        result = subprocess.run([binary, command, *map(str, args)], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, text=True, check=True, timeout=timeout,
                                pass_fds=(guard,))
        return result.stdout

    return call


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("binary", type=Path)
    parser.add_argument("archive_key", type=Path)
    parser.add_argument("scan_cap", type=int)
    parser.add_argument("--timeout", type=int, default=120)
    actions = parser.add_subparsers(dest="action", required=True)
    tick = actions.add_parser("tick")
    status = actions.add_parser("status")
    for action in (tick, status):
        action.add_argument("data", type=Path)
        action.add_argument("sql", type=Path)
    tick.add_argument("upstream", type=Path)
    tick.add_argument("file_cap", type=int)
    tick.add_argument("keep", type=int)
    status.add_argument("file_cap", type=int)
    status.add_argument("max_age_seconds", type=int)
    status.add_argument("--verify", action="store_true")
    status.add_argument("--prometheus", metavar="PROJECT", help="emit recovery status as Prometheus text")
    status.add_argument("--prometheus-file", type=Path, help="atomically write recovery metrics")
    restore = actions.add_parser("restore")
    restore.add_argument("at_ns", type=int)
    restore.add_argument("destination", type=Path)
    restore.add_argument("store_key", type=Path)
    restore.add_argument("log_cap", type=int)
    args = parser.parse_args()
    if not 0 < args.scan_cap < 1 << 64 or not 1 <= args.timeout <= 3600:
        parser.error("invalid checkpoint scan or deadline")
    if args.action == "status" and args.prometheus is not None and not valid_id(args.prometheus):
        parser.error("invalid Prometheus project identifier")
    if args.action == "status" and args.prometheus_file and not args.prometheus:
        parser.error("Prometheus file output requires a project identifier")
    os.umask(0o077)
    try:
        catalog = Catalog(args.catalog, operator(args.binary, args.archive_key, args.timeout))
        if args.action in ("tick", "status"):
            if not 0 < args.file_cap < 1 << 64:
                parser.error("invalid follower file limit")
            if len({args.data.resolve(), args.sql.resolve(), args.catalog.resolve()}) != 3:
                parser.error("catalog and follower directories must be distinct")
            followers = [Follower(folder, folder, None, args.file_cap, 0)
                         for folder in (args.data, args.sql)]
            if args.action == "tick":
                if not 1 <= args.keep <= 1024:
                    parser.error("invalid checkpoint retention limit")
                config = load_upstream(args.upstream)
                if not isinstance(config, dict) or config.get("store") != "checkpoint":
                    raise LifecycleError("Catalog upstream must select checkpoint")
                fetch = remote_fetch(config, args.timeout)
                result = catalog.tick(followers, fetch, args.keep, args.scan_cap)
            else:
                if not 0 < args.max_age_seconds < 1 << 32:
                    parser.error("invalid recovery-point age limit")
                result = catalog.status(followers, args.max_age_seconds * 1_000_000_000,
                                        args.scan_cap if args.verify else None)
        else:
            if not 0 < args.at_ns < 10 ** 20 or not 0 < args.log_cap < 1 << 64:
                parser.error("invalid checkpoint time or restore limit")
            result = catalog.restore(args.at_ns, args.destination, args.store_key,
                                     args.log_cap, args.scan_cap)
        if args.action == "status" and args.prometheus:
            content = checkpoint_metrics(args.prometheus, result)
            if args.prometheus_file:
                publish_metrics(args.prometheus_file, content)
            else:
                print(content, flush=True)
        else:
            print(json.dumps(result), flush=True)
        if args.action == "status" and result["status"] != "ready":
            return 2
    except (LifecycleError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Project checkpoint operation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
