#!/usr/bin/env python3
"""Private, bounded TLS passthrough for one Harbor project."""

import argparse
from contextlib import contextmanager, nullcontext
import errno
import ipaddress
import json
import os
from pathlib import Path
import re
import selectors
import signal
import socket
import socketserver
import stat
import subprocess
import sys
import threading
import time

from ebs_lifecycle import EbsProject, LifecycleError, aws_call, load_config, lock_volume
from fleet_lifecycle import (
    FleetProject, check_authority_volume, fleet_project, load_config as load_fleet_config,
)
from quorum_fleet import QuorumFleetProject


class SystemdProject:
    def __init__(self, config):
        # Economy (free tier) projects run under their own bounded template.
        template = "emda-server-economy" if config.get("economy") else "emda-server"
        self.unit = f"{template}@{config['project']}.service"
        self.timeout = config["timeout_seconds"]

    def operate(self, action, preferred=None):
        if action == "ensure" and preferred == "local":
            verb, expected = "start", "active"
        elif action == "sleep":
            verb, expected = "stop", "inactive"
        else:
            raise LifecycleError("Invalid local worker transition")
        deadline = time.monotonic() + self.timeout
        command = ["/usr/bin/systemctl", "--no-ask-password"]
        try:
            subprocess.run([*command, verb, self.unit], timeout=self.timeout, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            left = deadline - time.monotonic()
            if left <= 0:
                raise LifecycleError("Local worker transition deadline expired")
            status = subprocess.run(
                [*command, "show", "--property=ActiveState", "--property=MainPID", self.unit],
                timeout=left, check=True, capture_output=True, text=True,
            ).stdout.splitlines()
            if time.monotonic() >= deadline:
                raise LifecycleError("Local worker transition deadline expired")
            state = dict(line.split("=", 1) for line in status)
            pid = int(state["MainPID"])
            if state["ActiveState"] != expected or (pid > 0) != (verb == "start"):
                raise LifecycleError("Local worker transition could not be confirmed")
        except (subprocess.SubprocessError, ValueError, KeyError) as error:
            raise LifecycleError("Local worker transition could not be confirmed") from error
        return {"host": "127.0.0.1"} if verb == "start" else None


class Route:
    def __init__(self, project, settings, healthy, now=time.monotonic, pause=time.sleep):
        self.project = project
        self.settings = settings
        self.healthy = healthy
        self.now = now
        self.pause = pause
        self.lock = threading.Lock()
        self.drained = threading.Condition(self.lock)
        self.moving = False
        self.active = 0
        self.last_request = now()
        self.endpoint = None
        self.endpoint_term = None
        self.retry_after = 0
        self.unreachable = None

    def wait_ready(self, worker, term=None):
        host = str(ipaddress.IPv4Address(worker["host"]))
        endpoint = host, self.settings["port"]
        deadline = self.now() + self.settings["ready_timeout_seconds"]
        while True:
            left = deadline - self.now()
            if left <= 0:
                raise LifecycleError("Project worker readiness expired")
            if self.healthy(endpoint, min(left, 3)):
                self.check_term(term)
                if self.now() >= deadline:
                    raise LifecycleError("Project worker readiness expired")
                if isinstance(self.project, FleetProject):
                    owner = next(name for name, address in self.project.workers.items() if address == host)
                    self.project.record(worker["epoch"], owner, "route", "ready")
                return endpoint
            self.pause(min(1, max(0, deadline - self.now())))

    def recover_unreachable_owner(self, term):
        policy = self.settings.get("failover")
        if policy is None or self.active:
            return None
        state = self.project.operate("status")
        owner = state["owner"]
        if owner is None or state["target"] is not None or owner not in policy["workers"]:
            self.unreachable = None
            return None
        try:
            with socket.create_connection((self.project.workers[owner], self.settings["port"]),
                                          timeout=3):
                self.unreachable = None
                return None
        except OSError:
            pass
        identity = owner, state["epoch"]
        now = self.now()
        if self.unreachable is None or self.unreachable[0] != identity:
            self.unreachable = identity, now
            return None
        if now - self.unreachable[1] < policy["unreachable_seconds"]:
            return None
        replacement = next(worker for worker in policy["workers"] if worker != owner)
        self.unreachable = None
        return self.operate("move", replacement, term=term)

    def route_term(self):
        if isinstance(self.project, QuorumFleetProject):
            return self.project.require_leadership().term
        return None

    def check_term(self, term):
        if term is not None:
            return self.project.require_leadership(term).valid_until
        return float("inf")

    def operate(self, action, *args, term=None):
        if term is not None:
            return self.project.operate(action, *args, term=term)
        return self.project.operate(action, *args)

    def open_endpoint(self, term=None):
        term = self.route_term() if term is None else term
        self.check_term(term)
        if term != self.endpoint_term:
            self.endpoint = None
            self.endpoint_term = term
            self.retry_after = 0
            self.unreachable = None
        if self.endpoint is None:
            if self.now() < self.retry_after:
                raise LifecycleError("Project worker is in readiness retry delay")
            self.last_request = self.now()
            try:
                try:
                    worker = self.operate("ensure", self.settings["preferred_worker"], term=term)
                    endpoint = self.wait_ready(worker, term)
                except (OSError, LifecycleError):
                    replacement = self.recover_unreachable_owner(term)
                    if replacement is None:
                        raise
                    endpoint = self.wait_ready(replacement, term)
                self.check_term(term)
                self.endpoint = endpoint
                self.unreachable = None
            except Exception:
                self.retry_after = self.now() + 2
                raise
            finally:
                self.last_request = self.now()
        return self.endpoint

    @contextmanager
    def connect(self, term=None):
        if term is None:
            term = self.route_term()
        deadline = self.now() + self.settings["connection_seconds"]
        if not self.lock.acquire(timeout=self.settings["connection_seconds"]):
            raise LifecycleError("Timed out waiting for a project route")
        try:
            while True:
                left = deadline - self.now()
                if left <= 0:
                    raise LifecycleError("Timed out waiting for a project route or planned transfer")
                if not self.moving:
                    break
                self.drained.wait(left)
            self.check_term(term)
            endpoint = self.open_endpoint(term)
            self.check_term(term)
            self.active += 1
        finally:
            self.lock.release()
        try:
            try:
                limit = min(3, self.check_term(term) - time.monotonic())
                if limit <= 0:
                    raise LifecycleError("Route leadership expired before connection")
                upstream = socket.create_connection(endpoint, timeout=limit)
            except OSError:
                # Only failure to connect invalidates the route. Client
                # disconnects must not trigger repeated cloud control requests.
                with self.lock:
                    if self.endpoint is endpoint:
                        self.endpoint = None
                raise
            with upstream:
                # A short TLS record (e.g. ChangeCipherSpec) can precede
                # Finished and the request. Do not hold the latter behind
                # the worker's delayed ACK for the first record.
                upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.check_term(term)
                yield upstream
        finally:
            with self.lock:
                self.active -= 1
                self.last_request = self.now()
                if self.active == 0:
                    self.drained.notify_all()

    def move(self, worker):
        term = self.route_term()
        if worker not in self.project.workers:
            raise LifecycleError("Unknown replacement worker")
        deadline = self.now() + self.settings["connection_seconds"]
        if not self.lock.acquire(timeout=self.settings["connection_seconds"]):
            raise LifecycleError("Timed out waiting to drain the project route")
        try:
            if self.moving:
                raise LifecycleError("A planned worker transfer is already in progress")
            self.moving = True
            try:
                while True:
                    left = deadline - self.now()
                    if left <= 0:
                        raise LifecycleError("Timed out draining active project connections")
                    if not self.active:
                        break
                    self.drained.wait(left)
                state = self.project.operate("status")
                self.check_term(term)
                if state["target"] is not None and state["target"] != worker:
                    raise LifecycleError("Reconcile the recorded transfer before changing destination")
                self.endpoint = None
                self.retry_after = 0
                self.unreachable = None
                if state["target"] is None and state["owner"] != worker:
                    self.operate("sleep", term=term)
                self.check_term(term)
                replacement = self.operate("move", worker, term=term)
                endpoint = self.wait_ready(replacement, term)
                self.check_term(term)
                self.endpoint = endpoint
                self.endpoint_term = term
                return {"epoch": replacement["epoch"], "owner": worker}
            finally:
                self.moving = False
                self.last_request = self.now()
                self.drained.notify_all()
        finally:
            self.lock.release()

    def observation(self):
        if not self.lock.acquire(blocking=False):
            return {"state": "busy", "active": None, "controller_term": None}
        try:
            try:
                term = self.route_term()
            except LifecycleError:
                return {"state": "standby", "active": self.active, "controller_term": None}
            state = "uncached"
            if self.moving:
                state = "draining"
            elif self.endpoint is not None and self.endpoint_term == term:
                state = "cached"
            elif self.now() < self.retry_after:
                state = "retry"
            return {"state": state, "active": self.active, "controller_term": term}
        finally:
            self.lock.release()

    def sleep_if_idle(self):
        interval = self.settings["idle_seconds"]
        if interval is None or not self.lock.acquire(blocking=False):
            return
        try:
            if self.moving or self.active or self.now() - self.last_request < interval:
                return
            self.endpoint = None
            try:
                # Reconcile even after restart or an unsuccessful readiness probe.
                self.operate("sleep", term=self.route_term())
            finally:
                self.last_request = self.now()
        finally:
            self.lock.release()


def send_under_lease(target, payload, deadline, lease_deadline):
    pending = memoryview(payload)
    while pending:
        left = min(deadline, lease_deadline()) - time.monotonic()
        if left <= 0:
            raise LifecycleError("Route leadership or connection deadline expired")
        target.settimeout(min(left, 0.25))
        try:
            count = target.send(pending)
        except TimeoutError:
            continue
        if count == 0:
            raise BrokenPipeError("Worker closed its connection")
        pending = pending[count:]


def relay(client, upstream, timeout, lease_deadline=None):
    peers = {client: upstream, upstream: client}
    deadline = time.monotonic() + timeout
    with selectors.DefaultSelector() as selector:
        for peer in peers:
            selector.register(peer, selectors.EVENT_READ)
        while peers:
            active_until = min(deadline, lease_deadline()) if lease_deadline else deadline
            left = active_until - time.monotonic()
            if left <= 0:
                return
            for selected, _ in selector.select(min(left, 0.25) if lease_deadline else left):
                source = selected.fileobj
                target = peers[source]
                # Readiness can be stale after another socket's send or a
                # scheduling delay. Never extend the remaining budget.
                active_until = min(deadline, lease_deadline()) if lease_deadline else deadline
                left = active_until - time.monotonic()
                if left <= 0:
                    return
                source.settimeout(left)
                payload = source.recv(32768)
                if lease_deadline:
                    active_until = min(deadline, lease_deadline())
                left = active_until - time.monotonic()
                if left <= 0:
                    return
                if not payload:
                    del peers[source]
                    selector.unregister(source)
                    try:
                        target.shutdown(socket.SHUT_WR)
                    except OSError as error:
                        if error.errno not in (errno.ENOTCONN, errno.EPIPE):
                            raise
                elif lease_deadline:
                    send_under_lease(target, payload, deadline, lease_deadline)
                else:
                    target.settimeout(left)
                    target.sendall(payload)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    def __init__(self, address, route):
        self.route = route
        limit = route.settings["max_connections"]
        self.request_queue_size = limit
        self.slots = threading.BoundedSemaphore(limit)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        route = self.server.route
        try:
            term = route.route_term()
            with route.connect(term) as upstream:
                deadline = (lambda: route.check_term(term)) if term is not None else None
                relay(self.request, upstream, route.settings["connection_seconds"], deadline)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, LifecycleError, ValueError, KeyError, TypeError):
            # Avoid logging payloads, credentials or provider responses.
            print("Harbor connection could not be routed or completed", file=sys.stderr)


class ControlHandler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(5)
            line = self.rfile.readline(99)
            if not re.fullmatch(rb"[a-z0-9-]{1,48} (?:[a-z0-9-]{1,48}|\?)\n", line):
                raise LifecycleError("Invalid transfer request")
            project, worker = line.decode("ascii").split()
            route = self.server.route
            if project != route.project.config["project"]:
                raise LifecycleError("Control socket belongs to a different project")
            result = route.observation() if worker == "?" else route.move(worker)
        except (OSError, LifecycleError, ValueError):
            result = {"error": "Planned worker transfer could not be confirmed"}
        try:
            self.wfile.write(json.dumps(result).encode("ascii") + b"\n")
        except OSError:
            pass


@contextmanager
def control_server(path, route):
    if path is None:
        yield
        return
    validate_socket_directory(path.parent, None)
    remove_stale_socket(path)
    with socketserver.UnixStreamServer(str(path), ControlHandler) as server:
        path.chmod(0o600)
        server.route = route
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()
            path.unlink()


def read_private(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise LifecycleError("Expected a private controller-owned file")
        content = file.read(limit + 1)
        if len(content) > limit:
            raise LifecycleError("Controller file exceeds its size limit")
        return content


_CRL_OPTIONS = ("check_server_crl", "check_server_crl_chain")


def settings_from(path, workers, fleet=False):
    settings = json.loads(read_private(path, 8192))
    required = {
        "preferred_worker", "port", "idle_seconds", "ready_timeout_seconds",
        "max_connections", "connection_seconds", "server_name", "ca_file", "probe_token_file",
        "probe_credential",
    }
    if (not isinstance(settings, dict) or not required <= settings.keys()
            or settings.keys() - required - {"ingress_gid", "failover", *_CRL_OPTIONS}):
        raise LifecycleError("Invalid route configuration fields")
    for option in _CRL_OPTIONS:
        if type(settings.get(option, False)) is not bool:
            raise LifecycleError(f"Invalid route {option}")
    if "ingress_gid" in settings and (type(settings["ingress_gid"]) is not int
                                      or not 0 < settings["ingress_gid"] < (1 << 32) - 1):
        raise LifecycleError("Invalid route ingress group")
    if settings["preferred_worker"] not in workers:
        raise LifecycleError("Invalid route worker")
    if "failover" in settings:
        policy = settings["failover"]
        if not fleet or not isinstance(policy, dict) or set(policy) != {"workers", "unreachable_seconds"}:
            raise LifecycleError("Automatic failover requires a private fleet policy")
        candidates = policy["workers"]
        delay = policy["unreachable_seconds"]
        if (not isinstance(candidates, list) or not 2 <= len(candidates) <= len(workers)
                or any(not isinstance(worker, str) or worker not in workers for worker in candidates)
                or len(set(candidates)) != len(candidates)
                or settings["preferred_worker"] not in candidates
                or type(delay) is not int or not 1 <= delay <= 3600):
            raise LifecycleError("Invalid private fleet failover policy")
    for field in ("server_name", "ca_file", "probe_token_file", "probe_credential"):
        if not isinstance(settings[field], str) or not settings[field]:
            raise LifecycleError(f"Invalid route {field}")
    for field, maximum in (("port", 65535), ("ready_timeout_seconds", 300),
                           ("max_connections", 64), ("connection_seconds", 300),
                           ("idle_seconds", 86400)):
        value = settings[field]
        if field == "idle_seconds" and value is None:
            continue
        if type(value) is not int or not 1 <= value <= maximum:
            raise LifecycleError(f"Invalid route {field}")
    return settings


def remove_stale_socket(path):
    try:
        before = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(before.st_mode) or before.st_uid != os.geteuid():
        raise LifecycleError("Router path is not an owned socket")
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(1)
        try:
            probe.connect(str(path))
        except ConnectionRefusedError:
            current = path.lstat()
            if (before.st_dev, before.st_ino) != (current.st_dev, current.st_ino):
                raise LifecycleError("Router socket changed during validation")
            path.unlink()
        else:
            raise LifecycleError("Router socket is already serving")


def validate_socket_directory(parent, ingress_gid):
    info = parent.lstat()
    expected = 0o700 if ingress_gid is None else 0o2710
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != expected
            or (ingress_gid is not None and info.st_gid != ingress_gid)):
        raise LifecycleError("Router socket directory ownership or permissions are invalid")


def load_systemd_config(path):
    config = json.loads(read_private(path, 8192))
    required = {"project", "max_volume_bytes", "timeout_seconds"}
    if not isinstance(config, dict) or not required <= config.keys() <= required | {"economy"}:
        raise LifecycleError("Invalid local worker configuration fields")
    if "economy" in config and type(config["economy"]) is not bool:
        raise LifecycleError("Invalid local project economy flag")
    if not isinstance(config["project"], str) or not re.fullmatch(r"[a-z0-9-]{1,26}", config["project"]):
        raise LifecycleError("Invalid local project identifier")
    for name, maximum in (("max_volume_bytes", (1 << 64) - 1), ("timeout_seconds", 300)):
        value = config[name]
        if type(value) is not int or not 1 <= value <= maximum:
            raise LifecycleError(f"Invalid local project {name}")
    return config


def readiness_probe(project_id, volume_limit, settings):
    """Construct a fresh TLS context on each readiness attempt, never on relay traffic."""
    from emda_db import Client, ConnectError, ResponseUnknownError, ServerError

    token = read_private(Path(settings["probe_token_file"]), 128).decode("ascii").strip()
    if len(token) != 64 or any(char not in "0123456789abcdefABCDEF" for char in token):
        raise LifecycleError("Invalid probe token")

    # Preserve the old SDK call when the field is absent. An SDK without
    # CRL support must never get a retry with the configured check removed.
    policy = {k: True for k in _CRL_OPTIONS if settings.get(k)}

    def healthy(endpoint, timeout):
        client = Client(host=endpoint[0], port=endpoint[1], server_name=settings["server_name"],
                        project=project_id, credential=settings["probe_credential"],
                        token=token, ca_file=settings["ca_file"], timeout=timeout, **policy)
        try:
            status = client.project_status()
        except (ConnectError, ResponseUnknownError, ServerError):
            return False
        return (isinstance(status, dict) and status.get("storage") == "open"
                and type(status.get("max_volume_bytes")) is int
                and 0 < status["max_volume_bytes"] <= volume_limit)

    return healthy


def run(project_id, project, volume_limit, lock_key, settings, socket_path, lock_directory,
        control_path=None):
    healthy = readiness_probe(project_id, volume_limit, settings)
    ingress_gid = settings.get("ingress_gid")
    validate_socket_directory(socket_path.parent, ingress_gid)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    route = Route(project, settings, healthy)

    def reap():
        while not stop.wait(1):
            try:
                route.sleep_if_idle()
            except (OSError, LifecycleError, ValueError, KeyError, TypeError):
                print("Harbor idle transition could not be confirmed", file=sys.stderr)

    with lock_volume(lock_directory, lock_key):
        os.umask(0o077)
        remove_stale_socket(socket_path)
        leadership = project.leadership_session() if isinstance(project, QuorumFleetProject) else nullcontext()
        with Server(str(socket_path), route) as server, control_server(control_path, route), leadership:
            if ingress_gid is not None:
                if socket_path.lstat().st_gid != ingress_gid:
                    socket_path.unlink()
                    raise LifecycleError("Router socket did not inherit the ingress group")
                socket_path.chmod(0o620)
            server.timeout = 1
            reaper = threading.Thread(target=reap)
            reaper.start()
            try:
                while not stop.is_set():
                    server.handle_request()
            finally:
                stop.set()
                reaper.join()
                socket_path.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("route", type=Path)
    parser.add_argument("socket", type=Path)
    parser.add_argument("lock_directory", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--systemd", action="store_true", help="manage a local emda-server@ unit")
    mode.add_argument("--fleet", action="store_true", help="manage a project across a private fleet")
    parser.add_argument("--control-socket", type=Path, help="private socket for fleet status and transfers")
    args = parser.parse_args()
    if args.control_socket is not None and (
            not args.fleet or args.control_socket.resolve() == args.socket.resolve()):
        parser.error("planned transfer control requires a separate private fleet socket")
    try:
        if args.systemd:
            config = load_systemd_config(args.project)
            project = SystemdProject(config)
            lock_key = f"systemd-{config['project']}"
            limit = config["max_volume_bytes"]
            workers = ["local"]
        elif args.fleet:
            config = load_fleet_config(args.project)
            check_authority_volume(config, args.lock_directory)
            project = fleet_project(config, args.lock_directory)
            lock_key = f"fleet-{config['project']}"
            limit = config["max_volume_bytes"]
            workers = config["workers"]
        else:
            config = load_config(args.project)
            project = EbsProject(config, aws_call(config["region"]))
            lock_key = config["volume"]
            limit = config["max_volume_gib"] * (1 << 30)
            workers = config["workers"]
        run(config["project"], project, limit, lock_key, settings_from(args.route, workers, args.fleet),
            args.socket, args.lock_directory, args.control_socket)
    except (OSError, ValueError, ImportError, LifecycleError):
        print("Harbor router could not start with the supplied configuration", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
