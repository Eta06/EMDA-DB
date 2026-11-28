"""Fence Harbor controller commands at an independent storage provider."""

import argparse
import json
import os
from pathlib import Path
import selectors
import stat
import subprocess
import sys
import time

from ebs_lifecycle import LifecycleError, lock_volume
from fleet_lifecycle import valid_id


LIMIT = 8192


def read_term(directory, name):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return 0
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or not 2 <= info.st_size <= 20):
            raise LifecycleError("Invalid provider term file")
        raw = file.read(21)
        if not raw.endswith(b"\n") or not raw[:-1].isdigit():
            raise LifecycleError("Invalid provider term")
        term = int(raw)
        if not 0 < term < 1 << 63:
            raise LifecycleError("Invalid provider term")
        os.fsync(file.fileno())
    return term


def persist_term(directory, name, term):
    stage = name + ".next"
    try:
        os.unlink(stage, dir_fd=directory)
    except FileNotFoundError:
        pass
    fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                 dir_fd=directory)
    with os.fdopen(fd, "wb") as file:
        file.write(f"{term}\n".encode("ascii"))
        file.flush()
        os.fsync(file.fileno())
    os.replace(stage, name, src_dir_fd=directory, dst_dir_fd=directory)


def validate(request):
    required = {"action", "project", "worker", "epoch", "controller_term", "previous"}
    if not isinstance(request, dict) or set(request) != required:
        raise LifecycleError("Invalid fenced storage request")
    action, project, worker, epoch, term, previous = (
        request[key] for key in ("action", "project", "worker", "epoch", "controller_term", "previous")
    )
    if (action not in ("fence", "claim", "ensure", "sleep") or not valid_id(project)
            or type(epoch) is not int or not 0 <= epoch < 1 << 63
            or type(term) is not int or not 0 < term < 1 << 63
            or (epoch == 0 and (action != "fence" or worker is not None))
            or (epoch > 0 and not valid_id(worker))
            or (previous is not None and
                (action != "claim" or not valid_id(previous) or previous == worker))
            or (action == "claim" and (previous is None) != (epoch == 1))):
        raise LifecycleError("Invalid fenced storage request")


def matches(response, epoch, worker):
    return (isinstance(response, dict) and set(response) == {"epoch", "owner", "active"}
            and type(response["epoch"]) is int and response["epoch"] == epoch
            and response["owner"] == worker and type(response["active"]) is bool
            and (worker is not None or not response["active"]))


def fence_claim(payload, backend, fence, remaining, guard):
    # The storage backend may already have applied this claim before its reply
    # was lost. Confirm the current placement before retiring any export.
    proposed = {**payload, "action": "inspect", "previous": None}
    try:
        if matches(backend(proposed, remaining(), guard), payload["epoch"], payload["worker"]):
            return
    except LifecycleError:
        pass
    prior = {**proposed, "worker": payload["previous"], "epoch": payload["epoch"] - 1}
    if not matches(backend(prior, remaining(), guard), prior["epoch"], prior["worker"]):
        raise LifecycleError("Storage backend did not confirm the previous owner")
    response = fence({**prior, "action": "retire"}, remaining(), guard)
    if not matches(response, prior["epoch"], prior["worker"]) or response["active"]:
        raise LifecycleError("Storage fence did not confirm retirement")


def operate(root, request, backend, timeout, claim_fence=None):
    validate(request)
    project = request["project"]
    term = request["controller_term"]
    name = project + ".term"
    with lock_volume(root, project) as guard:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            previous = read_term(directory, name)
            if term < previous:
                raise LifecycleError("Storage provider rejected an old controller term")
            if term > previous:
                persist_term(directory, name, term)
            # A previous rename may have returned without a confirmed sync.
            os.fsync(directory)
        finally:
            os.close(directory)
        action = request["action"]
        payload = {key: value for key, value in request.items() if key != "controller_term"}
        if action == "fence":
            payload["action"] = "inspect"
        deadline = time.monotonic() + timeout

        def remaining():
            left = deadline - time.monotonic()
            if left <= 0:
                raise LifecycleError("Storage provider exceeded its deadline")
            return left

        if claim_fence is not None and action == "claim" and payload["previous"] is not None:
            fence_claim(payload, backend, claim_fence, remaining, guard)
        response = backend(payload, remaining(), guard)
        if (not matches(response, request["epoch"], request["worker"])
                or (action != "fence" and response["active"] != (action == "ensure"))):
            raise LifecycleError("Storage backend did not confirm placement")
        return response | {"controller_term": term}


def backend_command(path):
    if not path.is_absolute():
        raise LifecycleError("Storage backend path must be absolute")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
            or info.st_mode & 0o022 or not os.access(path, os.X_OK)):
        raise LifecycleError("Storage backend must be a trusted executable")

    def call(payload, timeout, guard):
        deadline = time.monotonic() + timeout
        with subprocess.Popen([path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, pass_fds=(guard,)) as process:
            try:
                process.stdin.write(json.dumps(payload).encode("ascii"))
                process.stdin.close()
                output = bytearray()
                with selectors.DefaultSelector() as ready:
                    ready.register(process.stdout, selectors.EVENT_READ)
                    while True:
                        left = deadline - time.monotonic()
                        if left <= 0 or not ready.select(left):
                            raise LifecycleError("Storage backend exceeded its deadline")
                        chunk = os.read(process.stdout.fileno(), LIMIT + 1 - len(output))
                        if not chunk:
                            break
                        output.extend(chunk)
                        if len(output) > LIMIT:
                            raise LifecycleError("Storage backend exceeded its response limit")
                if process.wait(timeout=max(0, deadline - time.monotonic())) != 0:
                    raise LifecycleError("Storage backend did not confirm the request")
                return json.loads(output)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()

    return call


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state_directory", type=Path)
    parser.add_argument("backend", type=Path)
    parser.add_argument("--claim-fence", type=Path)
    parser.add_argument("--timeout", type=int, default=15)
    args = parser.parse_args()
    if not 1 <= args.timeout <= 300:
        parser.error("invalid backend timeout")
    try:
        incoming = sys.stdin.buffer.read(LIMIT + 1)
        if len(incoming) > LIMIT:
            raise LifecycleError("Storage request exceeds its limit")
        config = json.loads(incoming)
        fence = backend_command(args.claim_fence) if args.claim_fence else None
        reply = operate(args.state_directory, config, backend_command(args.backend), args.timeout, fence)
        print(json.dumps(reply, sort_keys=True), flush=True)
    except (LifecycleError, OSError, ValueError, subprocess.SubprocessError):
        print("Storage provider did not confirm the fenced operation.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
