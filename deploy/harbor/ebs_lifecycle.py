#!/usr/bin/env python3
"""Single-controller lifecycle for dedicated Harbor EC2 workers and one EBS volume."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time


class LifecycleError(Exception):
    pass


class EbsProject:
    def __init__(self, config, call, now=time.monotonic, pause=time.sleep):
        self.config = config
        self.call = call
        self.now = now
        self.pause = pause
        self.deadline = None

    def request(self, name, *args):
        remaining = self.deadline - self.now()
        if remaining <= 0:
            raise LifecycleError("Provider deadline expired. Inspect status before retrying.")
        return self.call(name, args, remaining)

    def project_tag(self, obj):
        matching = [tag.get("Value") for tag in obj.get("Tags", []) if tag.get("Key") == "emda:project"]
        if matching != [self.config["project"]]:
            raise LifecycleError("Resource has an unexpected project tag")

    def describe_volume(self):
        volumes = self.request("describe-volumes", "--volume-ids", self.config["volume"])["Volumes"]
        if len(volumes) != 1:
            raise LifecycleError("Expected exactly one project volume")
        volume = volumes[0]
        self.project_tag(volume)
        if (volume["VolumeId"] != self.config["volume"]
                or volume["AvailabilityZone"] != self.config["zone"]
                or volume["VolumeType"] != "gp3"
                or volume.get("MultiAttachEnabled", False) is not False
                or volume.get("Encrypted") is not True
                or volume["Size"] > self.config["max_volume_gib"]):
            raise LifecycleError("Volume violates the project attachment, encryption or capacity policy")
        attachments = volume["Attachments"]
        if len(attachments) > 1:
            raise LifecycleError("Unexpected multiple volume attachments")
        if not attachments:
            if volume["State"] != "available":
                raise LifecycleError("Volume is not ready for exclusive attachment")
            return None
        attachment = attachments[0]
        if (attachment["InstanceId"] not in self.config["workers"]
                or attachment["Device"] != "/dev/sdf"
                or (attachment["State"] == "attached"
                    and attachment.get("DeleteOnTermination") is not False)
                or attachment["State"] not in ("attaching", "attached", "detaching")):
            raise LifecycleError("Unexpected volume attachment")
        return attachment

    def describe_instance(self, worker):
        reservations = self.request("describe-instances", "--instance-ids", worker)["Reservations"]
        instances = [instance for reservation in reservations for instance in reservation["Instances"]]
        if len(instances) != 1:
            raise LifecycleError("Expected exactly one project worker")
        instance = instances[0]
        self.project_tag(instance)
        if (instance["InstanceId"] != worker
                or instance["Placement"]["AvailabilityZone"] != self.config["zone"]
                or instance["RootDeviceType"] != "ebs"
                or instance["RootDeviceName"] == "/dev/sdf"):
            raise LifecycleError("Unexpected worker placement or root device")
        return instance

    def instance_state(self, worker):
        return self.describe_instance(worker)["State"]["Name"]

    def wait(self, read, done, allowed, label):
        while True:
            state = read()
            if done(state):
                return state
            if not allowed(state):
                raise LifecycleError(f"Unexpected provider state while {label}")
            delay = min(2, self.deadline - self.now())
            if delay <= 0:
                raise LifecycleError(f"Deadline expired while {label}. Inspect status before retrying.")
            self.pause(delay)

    def stop(self, worker):
        state = self.instance_state(worker)
        if state == "pending":
            state = self.wait(lambda: self.instance_state(worker), lambda value: value != "pending",
                              lambda _: True, "waiting for worker to boot")
        if state == "running":
            self.request("stop-instances", "--instance-ids", worker)
        elif state not in ("stopping", "stopped"):
            raise LifecycleError("Worker cannot be fenced")
        self.wait(lambda: self.instance_state(worker), lambda value: value == "stopped",
                  lambda value: value in ("running", "stopping"), "waiting for confirmed worker stop")

    def stable_attachment(self):
        def ready(value):
            return value is None or value["State"] == "attached"

        return self.wait(self.describe_volume, ready, lambda _: True, "waiting for volume transition")

    def operate(self, action, worker=None):
        self.deadline = self.now() + self.config["timeout_seconds"]
        if action == "status":
            attachment = self.describe_volume()
            owner = attachment["InstanceId"] if attachment else None
            return {"owner": owner, "attachment": attachment["State"] if attachment else None,
                    "instance_state": self.instance_state(owner) if owner else None}
        if action not in ("sleep", "wake", "move", "ensure") or (
                action != "sleep" and worker not in self.config["workers"]):
            raise LifecycleError("Unknown action or project worker")
        mount = self.stable_attachment()
        owner = mount["InstanceId"] if mount else None
        if action == "ensure" and owner is not None:
            worker = owner
        if action == "sleep":
            if owner:
                self.stop(owner)
            return {"owner": owner, "instance_state": "stopped" if owner else None}
        if owner != worker:
            if owner is not None and action != "move":
                raise LifecycleError("Volume already has a different owner. Use move for a handoff.")
            if self.instance_state(worker) != "stopped":
                raise LifecycleError("Replacement worker must be stopped before attachment")
            if owner is not None:
                self.stop(owner)
                current = self.describe_volume()
                if current is None or current["InstanceId"] != owner or current["State"] != "attached":
                    raise LifecycleError("Ownership changed during fencing")
                self.request("detach-volume", "--volume-id", self.config["volume"],
                             "--instance-id", owner, "--device", "/dev/sdf")
                self.wait(self.describe_volume, lambda value: value is None,
                          lambda value: value["InstanceId"] == owner, "waiting for confirmed detachment")
            self.request("attach-volume", "--volume-id", self.config["volume"],
                         "--instance-id", worker, "--device", "/dev/sdf")
            self.wait(self.describe_volume,
                      lambda value: value is not None and value["InstanceId"] == worker
                      and value["State"] == "attached",
                      lambda value: value is None or value["InstanceId"] == worker,
                      "waiting for exclusive attachment")
        state = self.instance_state(worker)
        if state == "stopping":
            self.wait(lambda: self.instance_state(worker), lambda value: value == "stopped",
                      lambda value: value == "stopping", "waiting for prior stop")
            state = "stopped"
        if state == "stopped":
            self.request("start-instances", "--instance-ids", worker)
        elif state not in ("pending", "running"):
            raise LifecycleError("Worker cannot be started")
        self.wait(lambda: self.instance_state(worker), lambda value: value == "running",
                  lambda value: value in ("stopped", "pending"), "waiting for worker boot")
        mount = self.describe_volume()
        if mount is None or mount["InstanceId"] != worker or mount["State"] != "attached":
            raise LifecycleError("Exclusive attachment could not be confirmed")
        result = {"owner": worker, "instance_state": "running"}
        if action == "ensure":
            instance = self.describe_instance(worker)
            if instance["State"]["Name"] != "running":
                raise LifecycleError("Worker stopped before route validation")
            result["host"] = instance["PrivateIpAddress"]
        return result


def load_config(path):
    with path.open("rb") as file:
        data = file.read(8193)
    if len(data) > 8192:
        raise LifecycleError("Project configuration exceeds 8 KiB")
    config = json.loads(data)
    if not isinstance(config, dict) or set(config) != {
            "project", "region", "zone", "volume", "workers", "max_volume_gib", "timeout_seconds"}:
        raise LifecycleError("Unexpected project configuration fields")
    patterns = {
        "project": r"[a-z][a-z0-9-]{0,47}",
        "region": r"[a-z]{2}(?:-[a-z0-9]+)+-\d+",
        "zone": r"[a-z]{2}(?:-[a-z0-9]+)+-\d+[a-z]",
        "volume": r"vol-[a-f0-9]{17}",
    }
    for field, pattern in patterns.items():
        if not isinstance(config[field], str) or not re.fullmatch(pattern, config[field]):
            raise LifecycleError(f"Invalid {field}")
    if config["zone"][:-1] != config["region"]:
        raise LifecycleError("Zone is outside the configured region")
    workers = config["workers"]
    if (not isinstance(workers, list) or not 1 <= len(workers) <= 16
            or any(not isinstance(worker, str) or not re.fullmatch(r"i-[a-f0-9]{17}", worker)
                   for worker in workers)
            or len(set(workers)) != len(workers)):
        raise LifecycleError("Invalid worker list")
    for field, low, high in (("max_volume_gib", 1, 65536), ("timeout_seconds", 1, 1800)):
        if type(config[field]) is not int or not low <= config[field] <= high:
            raise LifecycleError(f"Invalid {field}")
    return config


@contextmanager
def lock_volume(directory, volume):
    directory_fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        directory_stat = os.fstat(directory_fd)
        if directory_stat.st_uid != os.geteuid() or directory_stat.st_mode & 0o077:
            raise LifecycleError("Lock directory must be private and owned by the controller")
        lock = os.open(volume + ".lock", os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT | os.O_NONBLOCK,
                       0o600, dir_fd=directory_fd)
        try:
            lock_stat = os.fstat(lock)
            if (not stat.S_ISREG(lock_stat.st_mode) or lock_stat.st_nlink != 1
                    or lock_stat.st_uid != os.geteuid() or lock_stat.st_mode & 0o077):
                raise LifecycleError("Invalid controller lock file")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise LifecycleError("Another operation is in progress for this volume") from error
            yield lock
        finally:
            os.close(lock)
    finally:
        os.close(directory_fd)


def aws_call(region):
    def call(name, args, remaining):
        command = ["aws", "--no-cli-pager", "--region", region, "--output", "json", "ec2", name, *args]
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                    check=False, timeout=min(remaining, 30))
        except subprocess.TimeoutExpired as error:
            raise LifecycleError(f"AWS {name} timed out. Inspect status before retrying.") from error
        if result.returncode:
            raise LifecycleError(f"AWS {name} failed. Inspect status before retrying.")
        return json.loads(result.stdout) if result.stdout.strip() else None
    return call


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("lock_directory", type=Path)
    parser.add_argument("action", choices=("status", "sleep", "wake", "move"))
    parser.add_argument("worker", nargs="?")
    args = parser.parse_args()
    if (args.action in ("wake", "move")) != (args.worker is not None):
        parser.error("wake and move require one configured worker")
    try:
        config = load_config(args.config)
        project = EbsProject(config, aws_call(config["region"]))
        with lock_volume(args.lock_directory, config["volume"]):
            print(json.dumps(project.operate(args.action, args.worker)))
    except (LifecycleError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        print(f"Harbor lifecycle: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
