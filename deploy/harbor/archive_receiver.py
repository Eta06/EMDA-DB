"""Receive one encrypted backup on a project's independent Linux volume."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import sys

from ebs_lifecycle import LifecycleError, lock_volume

CHUNK = 128 * 1024


def check_volume(path, ceiling):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077
            or not path.is_mount() or info.st_dev == path.parent.stat().st_dev):
        raise LifecycleError("Expected a private, dedicated project mount")
    stats = os.statvfs(path)
    if not 0 < stats.f_blocks * stats.f_frsize <= ceiling:
        raise LifecycleError("Project mount exceeds its provisioned capacity")


def verify_existing(path, size, expected):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size != size):
            raise LifecycleError("Archive already exists with different properties")
        digest = hashlib.sha256()
        for chunk in iter(lambda: file.read(CHUNK), b""):
            digest.update(chunk)
        if digest.hexdigest() != expected:
            raise LifecycleError("Archive already exists with different contents")
        os.fsync(file.fileno())


def verify_input(stream, size, expected, output=None):
    digest = hashlib.sha256()
    remaining = size
    while remaining:
        chunk = stream.read(min(remaining, CHUNK))
        if not chunk:
            raise LifecycleError("Truncated archive")
        if remaining == size and not chunk.startswith(b"EMDAENC1"):
            raise LifecycleError("Expected an encrypted EMDA archive")
        if output is not None:
            output.write(chunk)
        digest.update(chunk)
        remaining -= len(chunk)
    if stream.read(1) or digest.hexdigest() != expected:
        raise LifecycleError("Archive length or digest does not match")


def receive(path, name, size, expected, stream):
    if not re.fullmatch(r"[a-z0-9-]{1,48}", name) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise LifecycleError("Invalid archive name or digest")
    if size < 8:
        raise LifecycleError("Invalid archive size")
    final = path / (name + ".emda")
    stage = path / ".incoming"
    with lock_volume(path, "receive"):
        parent = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            stage.unlink(missing_ok=True)
            if final.exists() or final.is_symlink():
                verify_existing(final, size, expected)
                verify_input(stream, size, expected)
            else:
                stats = os.fstatvfs(parent)
                if size > stats.f_bavail * stats.f_frsize:
                    raise LifecycleError("Insufficient project archive capacity")
                fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    with os.fdopen(fd, "wb") as output:
                        verify_input(stream, size, expected, output)
                        output.flush()
                        os.fsync(output.fileno())
                    os.link(stage, final, follow_symlinks=False)
                finally:
                    stage.unlink(missing_ok=True)
            os.fsync(parent)
        finally:
            os.close(parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("volume", type=Path)
    parser.add_argument("max_volume_bytes", type=int)
    parser.add_argument("name")
    parser.add_argument("size", type=int)
    parser.add_argument("sha256")
    args = parser.parse_args()
    try:
        check_volume(args.volume, args.max_volume_bytes)
        if args.size > args.max_volume_bytes:
            raise LifecycleError("Archive exceeds project capacity")
        receive(args.volume, args.name, args.size, args.sha256, sys.stdin.buffer)
    except (LifecycleError, OSError):
        print("Project archive was not confirmed. Inspect the destination before retrying.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
