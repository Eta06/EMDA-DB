"""Persistent placement for a Harbor project on an operator-owned fleet."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import threading
import time

from ebs_lifecycle import LifecycleError, lock_volume
from archive_receiver import check_volume
from operator_metrics import fleet_metrics, publish_metrics


def load_config(path):
    with path.open("rb") as file:
        data = file.read(8193)
    if len(data) > 8192:
        raise LifecycleError("Fleet configuration exceeds 8 KiB")
    config = json.loads(data)
    required = {"project", "workers", "provider", "max_volume_bytes", "timeout_seconds"}
    if (not isinstance(config, dict) or not required <= config.keys()
            or config.keys() - required - {"max_authority_bytes", "authority"}
            or {"max_authority_bytes", "authority"} <= config.keys()):
        raise LifecycleError("Invalid fleet configuration fields")
    if not valid_id(config["project"]):
        raise LifecycleError("Invalid fleet project")
    workers = config["workers"]
    if not isinstance(workers, dict) or not 1 <= len(workers) <= 16:
        raise LifecycleError("Invalid fleet worker map")
    if any(not valid_id(name) or not isinstance(host, str) for name, host in workers.items()):
        raise LifecycleError("Invalid fleet worker")
    hosts = [str(ipaddress.IPv4Address(host)) for host in workers.values()]
    if len(set(hosts)) != len(hosts):
        raise LifecycleError("Fleet workers must have distinct addresses")
    if not isinstance(config["provider"], str):
        raise LifecycleError("Invalid fleet provider")
    provider = Path(config["provider"])
    if not provider.is_absolute():
        raise LifecycleError("Fleet provider path must be absolute")
    metadata = provider.lstat()
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid not in (0, os.geteuid())
            or metadata.st_mode & 0o022 or not os.access(provider, os.X_OK)):
        raise LifecycleError("Fleet provider must be a trusted executable")
    for key, maximum in (("max_volume_bytes", (1 << 64) - 1), ("timeout_seconds", 300)):
        value = config[key]
        if type(value) is not int or not 1 <= value <= maximum:
            raise LifecycleError(f"Invalid fleet {key}")
    if "max_authority_bytes" in config and (
        type(config["max_authority_bytes"]) is not int or not 1 <= config["max_authority_bytes"] < 1 << 64
    ):
        raise LifecycleError("Invalid authority volume capacity")
    return config


def check_authority_volume(config, directory):
    if "max_authority_bytes" in config:
        check_volume(directory, config["max_authority_bytes"])


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9-]{1,48}", value)


def call_provider(program):
    def call(payload, timeout):
        try:
            result = subprocess.run([program], input=json.dumps(payload), text=True,
                                    capture_output=True, timeout=timeout, check=True)
            if len(result.stdout) > 8192:
                raise LifecycleError("Fleet provider response exceeds 8 KiB")
            return json.loads(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise LifecycleError("Fleet provider did not confirm the transition") from error
    return call


_AUDIT_LOCK = threading.Lock()


def emit_audit(project, epoch, worker, action, result):
    line = json.dumps({
        "action": action,
        "epoch": epoch,
        "project": project,
        "result": result,
        "worker": worker,
    }, sort_keys=True)
    with _AUDIT_LOCK:
        try:
            print(line, file=sys.stderr, flush=True)
        except OSError:
            # Operator log I/O cannot change a storage or routing decision.
            pass


class FleetProject:
    """Caller holds the project's lock for every operation, including routing."""

    def __init__(self, config, directory, provider, audit=None):
        self.config = config
        self.workers = config["workers"]
        self.state = directory / f"fleet-{config['project']}.json"
        self.provider = provider
        self.audit = audit
        check_authority_volume(config, directory)
        self.authority_device = directory.stat().st_dev if "max_authority_bytes" in config else None

    def record(self, epoch, worker, action, result):
        (self.audit or emit_audit)(self.config["project"], epoch, worker, action, result)

    def read(self):
        try:
            fd = os.open(self.state, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {"epoch": 0, "owner": None, "target": None}
        with os.fdopen(fd, "rb") as file:
            meta = os.fstat(file.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                    or meta.st_mode & 0o077 or meta.st_nlink != 1):
                raise LifecycleError("Invalid fleet state file")
            raw = file.read(8193)
            os.fsync(file.fileno())
        directory = os.open(self.state.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        if len(raw) > 8192:
            raise LifecycleError("Fleet state exceeds 8 KiB")
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != {"epoch", "owner", "target"}:
            raise LifecycleError("Invalid fleet state")
        epoch, owner, target = value["epoch"], value["owner"], value["target"]
        if (type(epoch) is not int or not 1 <= epoch < 1 << 63
                or any(worker is not None and (not valid_id(worker) or worker not in self.workers)
                       for worker in (owner, target))
                or (target is None and owner is None) or (target is not None and target == owner)):
            raise LifecycleError("Invalid fleet ownership")
        return value

    def write(self, state):
        directory = os.open(self.state.parent, os.O_RDONLY | os.O_DIRECTORY)
        candidate = self.state.with_suffix(".next")
        try:
            candidate.unlink(missing_ok=True)
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "wb") as file:
                    file.write(json.dumps(state).encode())
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(candidate, self.state)
                os.fsync(directory)
            finally:
                candidate.unlink(missing_ok=True)
        finally:
            os.close(directory)

    def operate(self, action, preferred=None):
        if self.authority_device is not None:
            check_authority_volume(self.config, self.state.parent)
            if self.state.parent.stat().st_dev != self.authority_device:
                raise LifecycleError("Fleet authority device changed")
        if action not in ("status", "ensure", "sleep", "move"):
            raise LifecycleError("Invalid fleet action")
        if action in ("ensure", "move") and preferred not in self.workers:
            raise LifecycleError("Unknown fleet worker")
        deadline = time.monotonic() + self.config["timeout_seconds"]
        state = self.read()
        if action == "status":
            return state
        owner = state["owner"]
        target = state["target"]
        if action == "sleep":
            if target is not None:
                raise LifecycleError("Cannot suspend during an unconfirmed transfer")
            if owner is not None:
                self.confirm("sleep", state, owner, deadline)
            return None
        if target is None and (owner is None or (action == "move" and owner != preferred)):
            target = preferred
            state = {"epoch": state["epoch"] + 1, "owner": owner, "target": target}
            self.write(state)
            self.record(state["epoch"], target, "transfer_intent", "recorded")
        if target is not None:
            if action == "move" and preferred != target:
                raise LifecycleError("Reconcile the recorded transfer before changing destination")
            self.confirm("claim", state, target, deadline)
            state = {"epoch": state["epoch"], "owner": target, "target": None}
            self.write(state)
            owner = target
        self.confirm("ensure", state, owner, deadline)
        return {"host": self.workers[owner], "epoch": state["epoch"]}

    def confirm(self, action, state, worker, deadline):
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LifecycleError("Fleet transition deadline expired")
            payload = {"action": action, "project": self.config["project"], "worker": worker,
                       "epoch": state["epoch"], "previous": state["owner"] if action == "claim" else None}
            response = self.provider(payload, remaining)
            if (not isinstance(response, dict) or set(response) != {"epoch", "owner", "active"}
                    or type(response["epoch"]) is not int or response["epoch"] != state["epoch"]
                    or response["owner"] != worker or response["active"] is not (action == "ensure")):
                raise LifecycleError("Fleet provider reported ambiguous ownership")
        except Exception:
            if action == "claim":
                self.record(state["epoch"], worker, "claim", "uncertain")
            raise
        if action == "claim":
            self.record(state["epoch"], worker, "claim", "confirmed")


def _request_router(path, project, command, timeout):
    parent = path.parent.lstat()
    endpoint = path.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or not stat.S_ISSOCK(endpoint.st_mode)
            or any(info.st_uid != os.geteuid() or info.st_mode & 0o077
                   for info in (parent, endpoint))):
        raise LifecycleError("Expected a private fleet control socket")
    with socket.socket(socket.AF_UNIX) as control:
        control.settimeout(timeout)
        control.connect(str(path))
        control.sendall(f"{project} {command}\n".encode("ascii"))
        with control.makefile("rb") as response:
            raw = response.readline(513)
    if len(raw) > 512 or not raw.endswith(b"\n"):
        raise LifecycleError("Unconfirmed fleet control response")
    return json.loads(raw)


def request_routed_move(path, project, worker, timeout):
    if not valid_id(project) or not valid_id(worker):
        raise LifecycleError("Invalid planned worker transfer")
    result = _request_router(path, project, worker, timeout)
    if (not isinstance(result, dict) or set(result) != {"owner", "epoch"}
            or result["owner"] != worker or type(result["epoch"]) is not int
            or not 0 < result["epoch"] < 1 << 63):
        raise LifecycleError("Unconfirmed planned worker transfer")
    return result


def request_route_status(path, project, timeout):
    if not valid_id(project):
        raise LifecycleError("Invalid fleet project")
    result = _request_router(path, project, "?", timeout)
    if not isinstance(result, dict) or set(result) != {"state", "active", "controller_term"}:
        raise LifecycleError("Invalid route status")
    state, active, term = result["state"], result["active"], result["controller_term"]
    if (state not in ("busy", "standby", "uncached", "draining", "cached", "retry")
            or (active is None) != (state == "busy")
            or (active is not None and (type(active) is not int or active < 0))
            or (term is not None and (state in ("busy", "standby")
                                      or type(term) is not int or not 0 < term < 1 << 63))):
        raise LifecycleError("Invalid route status")
    return result


def fleet_project(config, directory):
    provider = call_provider(config["provider"])
    if "authority" in config:
        from quorum_fleet import quorum_project
        return quorum_project(config, directory, provider)
    return FleetProject(config, directory, provider)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("action", choices=("status", "move"))
    parser.add_argument("worker", nargs="?")
    parser.add_argument("--router-control", type=Path)
    parser.add_argument("--control-timeout", type=int, default=120)
    metrics = parser.add_mutually_exclusive_group()
    metrics.add_argument("--prometheus", action="store_true", help="emit private status as Prometheus text")
    metrics.add_argument("--prometheus-file", type=Path, help="atomically write private placement or route metrics")
    args = parser.parse_args()
    if args.router_control and not 1 <= args.control_timeout <= 900:
        parser.error("router control requires a valid deadline")
    if args.router_control and args.action == "status" and args.worker is not None:
        parser.error("route status does not accept a worker")
    if (args.prometheus or args.prometheus_file) and args.action != "status":
        parser.error("Prometheus output requires status")
    try:
        config = load_config(args.config)
        check_authority_volume(config, args.directory)
        if args.router_control:
            if args.action == "status":
                result = request_route_status(args.router_control, config["project"], args.control_timeout)
            else:
                result = request_routed_move(args.router_control, config["project"],
                                            args.worker, args.control_timeout)
        elif "authority" in config:
            if args.action != "status":
                raise LifecycleError("Quorum moves require the active router control socket")
            result = fleet_project(config, args.directory).operate("status")
        else:
            with lock_volume(args.directory, f"fleet-{config['project']}"):
                project = fleet_project(config, args.directory)
                result = project.operate(args.action, args.worker)
        if args.prometheus_file:
            publish_metrics(args.prometheus_file, fleet_metrics(config["project"], result))
        elif args.prometheus:
            print(fleet_metrics(config["project"], result))
        else:
            print(json.dumps(result, sort_keys=True))
    except (LifecycleError, OSError, ValueError):
        print("Fleet transition unavailable. Inspect the durable state before retrying.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
