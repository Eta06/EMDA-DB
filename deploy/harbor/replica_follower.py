"""Advance a single-store archive follower from an authenticated segment inbox."""

import argparse
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import stat
import subprocess
import sys
import time

from ebs_lifecycle import LifecycleError, lock_volume
from archive_receiver import check_volume


class UpstreamUnavailable(LifecycleError):
    pass


class Follower:
    def __init__(self, root, inbox, call, file_cap, scan_cap, volume_cap=None, fetch=None):
        self.root = root
        self.inbox = inbox
        self.call = call
        self.file_cap = file_cap
        self.scan_cap = scan_cap
        self.state = root / "cursor.json"
        self.synced_cursor = None
        self.volume_cap = volume_cap
        self.device = root.stat().st_dev if volume_cap is not None else None
        self.fetch = fetch

    def verify_volume(self):
        if self.device is not None:
            check_volume(self.root, self.volume_cap)
            if self.root.stat().st_dev != self.device:
                raise LifecycleError("Follower volume changed")

    def sync(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def archive(self, slot):
        return self.root / f"archive-{slot}.emda"

    def read_cursor(self):
        fd = os.open(self.state, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise LifecycleError("Invalid follower cursor file")
            raw = file.read(1025)
            stamp = cursor_stamp(info)
            if stamp != self.synced_cursor:
                os.fsync(file.fileno())
                self.sync()
                self.synced_cursor = stamp
        if len(raw) > 1024:
            raise LifecycleError("Follower cursor exceeds its size limit")
        cursor = json.loads(raw)
        if (not isinstance(cursor, dict) or set(cursor) != {"slot", "end"}
                or type(cursor["slot"]) is not int or cursor["slot"] not in (0, 1)
                or type(cursor["end"]) is not int or not 0 < cursor["end"] <= 1 << 40):
            raise LifecycleError("Invalid follower cursor")
        archive = self.archive(cursor["slot"]).lstat()
        if (not stat.S_ISREG(archive.st_mode) or archive.st_uid != os.geteuid()
                or archive.st_mode & 0o077 or not 0 < archive.st_size <= self.file_cap):
            raise LifecycleError("Invalid current follower archive")
        return cursor

    def publish(self, slot, end):
        stage = self.root / ".cursor.next"
        stage.unlink(missing_ok=True)
        fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w") as file:
                json.dump({"slot": slot, "end": end}, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(stage, self.state)
            self.sync()
            self.synced_cursor = cursor_stamp(self.state.stat())
        finally:
            stage.unlink(missing_ok=True)
        return {"slot": slot, "end": end}

    def verified_end(self, archive, guard):
        return reported_end(self.call("encrypted-verify", archive, self.scan_cap, guard=guard))

    def initialize(self, seed):
        self.verify_volume()
        with lock_volume(self.root, "follower") as guard:
            if self.state.exists() or self.state.is_symlink():
                raise LifecycleError("Follower is already initialized")
            archive = self.archive(0)
            if seed.resolve() == archive.resolve():
                raise LifecycleError("Seed must be outside the follower's archive slot")
            archive.unlink(missing_ok=True)
            fd = os.open(seed, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                with os.fdopen(fd, "rb") as source:
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= self.file_cap:
                        raise LifecycleError("Seed exceeds the follower file budget")
                    target_fd = os.open(archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                    with os.fdopen(target_fd, "wb") as target:
                        remaining = info.st_size
                        while remaining:
                            chunk = source.read(min(remaining, 128 * 1024))
                            if not chunk:
                                raise LifecycleError("Seed was truncated")
                            target.write(chunk)
                            remaining -= len(chunk)
                        if source.read(1):
                            raise LifecycleError("Seed grew during import")
                        target.flush()
                        os.fsync(target.fileno())
                end = self.verified_end(archive, guard)
            except Exception:
                archive.unlink(missing_ok=True)
                raise
            self.sync()
            return self.publish(0, end)

    def status(self):
        self.verify_volume()
        with lock_volume(self.root, "follower"):
            return self.read_cursor()

    def advance(self):
        self.verify_volume()
        with lock_volume(self.root, "follower") as guard:
            current = self.read_cursor()
            segment = self.inbox / f"segment-{current['end']}.emda"
            pulled = False
            try:
                meta = segment.lstat()
            except FileNotFoundError:
                if self.fetch is None:
                    return None
                segment = self.root / ".upstream.segment"
                segment.unlink(missing_ok=True)
                if not self.fetch(current["end"], segment, self.file_cap, guard):
                    return None
                pulled = True
                meta = segment.lstat()
            if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= self.file_cap:
                raise LifecycleError("Invalid segment file")
            slot = 1 - current["slot"]
            archive = self.archive(slot)
            archive.unlink(missing_ok=True)
            end = reported_end(self.call("encrypted-segment-apply", self.archive(current["slot"]),
                                         segment, archive, self.file_cap, self.scan_cap,
                                         guard=guard))
            if end <= current["end"]:
                raise LifecycleError("Segment did not advance the follower")
            if pulled:
                segment.unlink()
            return self.publish(slot, end)


def cursor_stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def reported_end(response):
    status = json.loads(response)
    end = status.get("verified_log_bytes") if isinstance(status, dict) else None
    if type(end) is not int or not 0 < end <= 1 << 40:
        raise LifecycleError("Archive command did not report an admissible logical end")
    return end


def operator(binary, key, timeout):
    binary = binary.absolute()
    key = key.absolute()

    def run(command, *args, guard):
        args = list(map(str, args))
        args.insert(1 if command == "encrypted-verify" else 3, str(key))
        try:
            result = subprocess.run(
                [str(binary), command, *args], stdin=subprocess.DEVNULL,
                capture_output=True, text=True, check=True, timeout=timeout,
                pass_fds=(guard,),
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise LifecycleError("Follower archive command failed") from error
        return result.stdout
    return run


def load_upstream(path):
    with path.open("rb") as file:
        raw = file.read(8193)
    if len(raw) > 8192:
        raise LifecycleError("Upstream configuration exceeds 8 KiB")
    return json.loads(raw)


def remote_fetch(config, timeout):
    if not isinstance(config, dict) or set(config) != {"host", "socket", "binary", "store"}:
        raise LifecycleError("Invalid upstream configuration")
    if not all(isinstance(value, str) for value in config.values()):
        raise LifecycleError("Invalid upstream value")
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.@_-]{0,254}", config["host"])
            or not Path(config["socket"]).is_absolute()
            or not Path(config["binary"]).is_absolute()
            or config["store"] not in ("data", "sql", "checkpoint")):
        raise LifecycleError("Invalid upstream selector")

    def fetch(start, destination, cap, guard):
        cap = min(cap, 64 << 20)
        command = shlex.join([config["binary"], "replication-fetch", config["socket"],
                              config["store"], str(start), str(cap)])
        stage = destination.parent / ".upstream.pull"
        stage.unlink(missing_ok=True)
        fd = os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as output, subprocess.Popen(
                ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                 "-oClearAllForwardings=yes", "-oConnectTimeout=8", config["host"], command],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                pass_fds=(guard,),
            ) as source:
                deadline = time.monotonic() + timeout
                remaining = cap
                try:
                    with selectors.DefaultSelector() as ready:
                        ready.register(source.stdout, selectors.EVENT_READ)
                        while True:
                            left = deadline - time.monotonic()
                            if left <= 0 or not ready.select(left):
                                raise UpstreamUnavailable("Timed out fetching replica segment")
                            data = os.read(source.stdout.fileno(), min(128 * 1024, remaining + 1))
                            if not data:
                                break
                            remaining -= len(data)
                            if remaining < 0:
                                raise LifecycleError("Upstream segment exceeds follower file cap")
                            output.write(data)
                    status = source.wait(timeout=max(0, deadline - time.monotonic()))
                    if status == 3 and remaining == cap:
                        return False
                    if status in (75, 255):
                        raise UpstreamUnavailable("SSH transport is unavailable")
                    if status != 0 or remaining == cap:
                        raise LifecycleError("Upstream did not provide a segment")
                    output.flush()
                    os.fsync(output.fileno())
                finally:
                    if source.poll() is None:
                        source.kill()
                        source.wait()
            os.link(stage, destination, follow_symlinks=False)
            stage.unlink()
            parent = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
            return True
        except subprocess.TimeoutExpired as error:
            raise UpstreamUnavailable("Timed out waiting for replica transport") from error
        except subprocess.SubprocessError as error:
            raise LifecycleError("Upstream segment transfer failed") from error
        finally:
            stage.unlink(missing_ok=True)

    return fetch


def follow(follower, interval, page_delay=0):
    retry = max(interval, 1)
    unavailable = False
    while True:
        try:
            cursor = follower.advance()
        except UpstreamUnavailable:
            if not unavailable:
                print("Follower lost upstream SSH access and will retry from its confirmed cursor.",
                      file=sys.stderr, flush=True)
            unavailable = True
            time.sleep(retry)
            retry = min(2 * retry, 60)
            continue
        if unavailable:
            print("Follower reconnected to its upstream.", file=sys.stderr, flush=True)
        unavailable = False
        retry = max(interval, 1)
        if cursor is None:
            time.sleep(interval)
        else:
            print(json.dumps(cursor), flush=True)
            if page_delay:
                time.sleep(page_delay)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("inbox", type=Path)
    parser.add_argument("binary", type=Path)
    parser.add_argument("archive_key", type=Path)
    parser.add_argument("max_file_bytes", type=int)
    parser.add_argument("max_scan_bytes", type=int)
    parser.add_argument("action", choices=("initialize", "status", "advance", "follow"))
    parser.add_argument("--seed", type=Path)
    parser.add_argument("--interval", type=float, default=1)
    parser.add_argument("--page-delay", type=float, default=0,
                        help="seconds to wait after confirming each page in follow mode")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--max-volume-bytes", type=int)
    parser.add_argument("--upstream", type=Path, help="JSON file with SSH host, binary, socket and store")
    args = parser.parse_args()
    if (not 0.1 <= args.interval <= 60 or not 1 <= args.timeout <= 3600
            or not 0 <= args.page_delay <= 60 or (args.page_delay and args.action != "follow")
            or args.max_file_bytes <= 0 or args.max_scan_bytes <= 0
            or (args.max_volume_bytes is not None and args.max_volume_bytes <= 0)
            or (args.seed is not None) != (args.action == "initialize")):
        parser.error("invalid follower limits, page delay or seed argument")
    os.umask(0o077)
    try:
        fetch = None
        if args.upstream is not None:
            config = load_upstream(args.upstream)
            if not isinstance(config, dict) or config.get("store") not in ("data", "sql"):
                raise LifecycleError("Follower upstream must select data or SQL")
            fetch = remote_fetch(config, args.timeout)
        follower = Follower(args.root, args.inbox, operator(args.binary, args.archive_key, args.timeout),
                            args.max_file_bytes, args.max_scan_bytes, args.max_volume_bytes, fetch)
        if args.action == "initialize":
            print(json.dumps(follower.initialize(args.seed)), flush=True)
        elif args.action == "status":
            print(json.dumps(follower.status()), flush=True)
        elif args.action == "advance":
            cursor = follower.advance()
            if cursor is not None:
                print(json.dumps(cursor), flush=True)
        else:
            follow(follower, args.interval, args.page_delay)
    except (LifecycleError, OSError, ValueError):
        print("Follower stopped without confirming a new cursor. Inspect the current archive.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
