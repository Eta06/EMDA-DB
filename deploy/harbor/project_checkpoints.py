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
    tick.add_argument("data", type=Path)
    tick.add_argument("sql", type=Path)
    tick.add_argument("upstream", type=Path)
    tick.add_argument("file_cap", type=int)
    tick.add_argument("keep", type=int)
    restore = actions.add_parser("restore")
    restore.add_argument("at_ns", type=int)
    restore.add_argument("destination", type=Path)
    restore.add_argument("store_key", type=Path)
    restore.add_argument("log_cap", type=int)
    args = parser.parse_args()
    if not 0 < args.scan_cap < 1 << 64 or not 1 <= args.timeout <= 3600:
        parser.error("invalid checkpoint scan or deadline")
    os.umask(0o077)
    try:
        catalog = Catalog(args.catalog, operator(args.binary, args.archive_key, args.timeout))
        if args.action == "tick":
            if not 0 < args.file_cap < 1 << 64 or not 1 <= args.keep <= 1024:
                parser.error("invalid checkpoint file or retention limit")
            if len({args.data.resolve(), args.sql.resolve(), args.catalog.resolve()}) != 3:
                parser.error("catalog and follower directories must be distinct")
            config = load_upstream(args.upstream)
            if not isinstance(config, dict) or config.get("store") != "checkpoint":
                raise LifecycleError("Catalog upstream must select checkpoint")
            fetch = remote_fetch(config, args.timeout)
            followers = [Follower(folder, folder, None, args.file_cap, 0)
                         for folder in (args.data, args.sql)]
            result = catalog.tick(followers, fetch, args.keep, args.scan_cap)
        else:
            if not 0 < args.at_ns < 10 ** 20 or not 0 < args.log_cap < 1 << 64:
                parser.error("invalid checkpoint time or restore limit")
            result = catalog.restore(args.at_ns, args.destination, args.store_key,
                                     args.log_cap, args.scan_cap)
        print(json.dumps(result), flush=True)
    except (LifecycleError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Project checkpoint operation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
