"""Retire a private systemd-managed Ceph RBD export before a Harbor claim."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid

from ebs_lifecycle import LifecycleError, lock_volume
from fleet_lifecycle import valid_id
from route import read_private
from term_provider import backend_command, matches


LIMIT = 8192


def load_config(path):
    config = json.loads(read_private(path, LIMIT))
    fields = {"project", "ceph_config", "ceph_name", "ceph_keyring", "fsid", "image", "image_id"}
    if not isinstance(config, dict) or config.keys() != fields:
        raise LifecycleError("Invalid Ceph fence configuration")
    if (not all(isinstance(value, str) for value in config.values())
            or not valid_id(config["project"])
            or not re.fullmatch(r"client\.[A-Za-z0-9_.-]{1,96}", config["ceph_name"])
            or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}", config["image"])
            or not re.fullmatch(r"[0-9a-f]{1,32}", config["image_id"])
            or str(uuid.UUID(config["fsid"])) != config["fsid"]):
        raise LifecycleError("Invalid Ceph fence identity")
    for field in ("ceph_config", "ceph_keyring"):
        path = Path(config[field])
        if not path.is_absolute() or "\0" in config[field]:
            raise LifecycleError("Ceph configuration paths must be absolute")
    return config


def validate_request(config, request):
    if (not isinstance(request, dict)
            or request.keys() != {"action", "project", "worker", "epoch", "previous"}
            or request["action"] != "retire" or request["previous"] is not None
            or request["project"] != config["project"] or not valid_id(request["worker"])
            or type(request["epoch"]) is not int or not 0 < request["epoch"] < 1 << 63):
        raise LifecycleError("Invalid Ceph retirement request")


def session_address(value):
    if not isinstance(value, str):
        raise LifecycleError("Invalid Ceph watcher address")
    match = re.fullmatch(r"(?:v[12]:)?(\[[0-9a-fA-F:]+\]|[0-9.]+):([0-9]{1,5})/([0-9]{1,20})", value)
    if match is None or int(match[2]) > 65535 or not 0 < int(match[3]) < 1 << 64:
        raise LifecycleError("Invalid Ceph watcher address")
    if ipaddress.ip_address(match[1].strip("[]")).is_unspecified:
        raise LifecycleError("Invalid Ceph watcher address")
    return value


def sync_receipt(path, receipt):
    if receipt is not None:
        temporary = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False)
        try:
            with temporary:
                json.dump(receipt, temporary)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary.name, path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def retire(directory, config, request, fence, power_off=None):
    validate_request(config, request)
    project, worker, epoch = (request[key] for key in ("project", "worker", "epoch"))
    instance = f"{project}.{worker}"
    with lock_volume(directory, instance) as guard:
        fence.verify_image()
        receipt_path = directory / (instance + ".retirement")
        identity = {"fsid": config["fsid"], "image_id": config["image_id"], "epoch": epoch}
        try:
            receipt = json.loads(read_private(receipt_path, LIMIT))
        except FileNotFoundError:
            receipt = None
        if receipt is not None:
            if (not isinstance(receipt, dict) or receipt.keys() != identity.keys() | {"address"}
                    or type(receipt["epoch"]) is not int or not 0 < receipt["epoch"] <= epoch
                    or receipt["fsid"] != identity["fsid"] or receipt["image_id"] != identity["image_id"]):
                raise LifecycleError("Unexpected Ceph gateway retirement state")
            if receipt["address"] is not None:
                session_address(receipt["address"])
        if receipt is None or receipt["epoch"] != epoch:
            receipt = {**identity, "address": fence.watcher()}
            sync_receipt(receipt_path, receipt)
        else:
            # A previous replacement may have returned before its directory sync.
            sync_receipt(receipt_path, None)
        if power_off is None:
            fence.stop(instance)
        else:
            proof = power_off({**request, "action": "power_off"}, guard)
            if not matches(proof, epoch, worker) or proof["active"]:
                raise LifecycleError("Independent gateway power fence was not confirmed")
        after = fence.watcher()
        address = receipt["address"]
        if after is not None and after != address:
            raise LifecycleError("Ceph observed an unexpected remaining writer")
        if address is not None:
            fence.blocklist(address)
        return {"epoch": epoch, "owner": worker, "active": False}


class CephFence:
    def __init__(self, config, run):
        self.config = config
        self.run = run

    def ceph(self, tool, *args):
        return self.run(["/usr/bin/" + tool, "--conf", self.config["ceph_config"], "--name",
                         self.config["ceph_name"], "--keyring", self.config["ceph_keyring"], *args])

    def verify_image(self):
        if self.ceph("ceph", "fsid").strip().decode("ascii") != self.config["fsid"]:
            raise LifecycleError("Ceph cluster identity does not match")
        info = json.loads(self.ceph("rbd", "info", self.config["image"], "--format", "json"))
        if (not isinstance(info, dict) or info.get("id") != self.config["image_id"]
                or not isinstance(info.get("features"), list) or "exclusive-lock" not in info["features"]):
            raise LifecycleError("Ceph image identity or exclusive-lock feature does not match")

    def watcher(self):
        state = json.loads(self.ceph("rbd", "status", self.config["image"], "--format", "json"))
        watchers = state.get("watchers") if isinstance(state, dict) else None
        if (not isinstance(watchers, list) or len(watchers) > 1
                or any(not isinstance(entry, dict) for entry in watchers)):
            raise LifecycleError("Ceph gateway has ambiguous watchers")
        return session_address(watchers[0].get("address")) if watchers else None

    def stop(self, instance):
        unit = f"emda-rbd-gateway@{instance}.service"
        command = ["/usr/bin/systemctl", "--no-ask-password"]
        required = {"LoadState": "loaded", "KillMode": "control-group", "Restart": "no", "SendSIGKILL": "yes"}
        properties = [f"--property={name}" for name in required | {
            "MainPID": "0", "ControlPID": "0", "ActiveState": "inactive",
        }]

        def inspect():
            output = self.run([*command, "show", *properties, unit]).decode("ascii")
            return dict(line.split("=", 1) for line in output.splitlines())

        current = inspect()
        if any(current.get(field) != value for field, value in required.items()):
            raise LifecycleError("Invalid systemd gateway stop policy")
        self.run([*command, "stop", unit])
        stopped = inspect()
        if any(stopped.get(field) != value for field, value in
               (required | {"MainPID": "0", "ControlPID": "0", "ActiveState": "inactive"}).items()):
            raise LifecycleError("Gateway export did not stop")
        try:
            os.lstat(f"/run/emda-rbd-{instance}/volume.sock")
        except FileNotFoundError:
            return
        raise LifecycleError("Gateway export socket still exists")

    def blocklist(self, address):
        self.ceph("ceph", "osd", "blocklist", "add", address)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--host-fencer", type=Path, help="independent gateway power fencing executable")
    args = parser.parse_args()
    if not 1 <= args.timeout <= 300:
        parser.error("invalid retirement timeout")
    deadline = time.monotonic() + args.timeout

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise LifecycleError("Ceph retirement deadline expired")
        return left

    def run(command):
        result = subprocess.run(command, timeout=remaining(), check=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if len(result.stdout) > LIMIT:
            raise LifecycleError("Ceph retirement response exceeded its limit")
        return result.stdout

    try:
        config = load_config(args.config)
        incoming = sys.stdin.buffer.read(LIMIT + 1)
        if len(incoming) > LIMIT:
            raise LifecycleError("Ceph retirement request exceeds its limit")
        power_off = None
        if args.host_fencer:
            fencer = backend_command(args.host_fencer)

            def power_off(request, guard):
                return fencer(request, remaining(), guard)

        result = retire(args.directory, config, json.loads(incoming), CephFence(config, run), power_off)
        print(json.dumps(result), flush=True)
    except (LifecycleError, OSError, ValueError, subprocess.SubprocessError):
        print("Ceph gateway retirement could not be confirmed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
