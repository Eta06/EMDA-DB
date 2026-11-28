"""Fleet controller with renewable quorum leadership and provider fencing."""

from contextlib import contextmanager
import os
from pathlib import Path
import ssl
import stat
import threading
import time

from ebs_lifecycle import LifecycleError
from fleet_lifecycle import FleetProject
from quorum_authority import AuthorityConflict, EtcdGateway, QuorumAuthority


class FleetLeadership:
    def __init__(self, authority, prepare, stop, interval=1):
        self.authority = authority
        self.prepare = prepare
        self.stop = stop
        self.interval = interval
        self.token = None

    def require(self, term=None):
        token = self.token
        if (token is None or self.stop.is_set() or self.authority.now() >= token.valid_until
                or (term is not None and token.term != term)):
            raise AuthorityConflict("No active fleet leadership for this operation")
        return token

    def run(self):
        try:
            while not self.stop.is_set():
                try:
                    if self.token is None:
                        candidate = self.authority.acquire()
                        if candidate is not None:
                            try:
                                if self.stop.is_set():
                                    raise AuthorityConflict("Fleet controller is stopping")
                                self.prepare(candidate)
                                if self.stop.is_set() or self.authority.now() >= candidate.valid_until:
                                    raise AuthorityConflict("Leadership expired during promotion")
                            except (LifecycleError, OSError, ValueError, TypeError, KeyError):
                                self.authority.release(candidate)
                                raise
                            self.token = candidate
                    else:
                        self.token = self.authority.renew(self.require())
                except (LifecycleError, OSError, ValueError, TypeError, KeyError):
                    # Leave the lease to expire on uncertain renewal rather than
                    # continuing to admit requests under a stale term.
                    self.token = None
                self.stop.wait(self.interval)
        finally:
            token, self.token = self.token, None
            if token is not None:
                self.authority.release(token)


class QuorumFleetProject(FleetProject):
    def __init__(self, config, directory, provider, authority):
        super().__init__(config, directory, provider)
        self.authority = authority
        self.leadership = None

    @contextmanager
    def leadership_session(self):
        stop = threading.Event()
        self.leadership = FleetLeadership(self.authority, self.prepare, stop)
        task = threading.Thread(target=self.leadership.run, name="harbor-quorum")
        task.start()
        try:
            yield
        finally:
            stop.set()
            task.join()

    def require_leadership(self, term=None):
        if self.leadership is None:
            raise AuthorityConflict("Fleet leadership is inactive")
        return self.leadership.require(term)

    def placement(self):
        state = self.authority.read()
        if any(worker is not None and worker not in self.workers for worker in (state.owner, state.target)):
            raise LifecycleError("Quorum placement references an unknown worker")
        return state

    def prepare(self, token):
        state = self.placement()
        deadline = time.monotonic() + self.config["timeout_seconds"]
        if state.target is None:
            self.confirm_term("fence", state, state.owner, token, deadline)
        else:
            self.claim(state, token, deadline)
        # Route admission remains closed until the provider confirms this term.

    def claim(self, state, token, deadline):
        try:
            self.confirm_term("claim", state, state.target, token, deadline)
        except LifecycleError:
            self.record(state.epoch, state.target, "claim", "uncertain")
            raise
        self.record(state.epoch, state.target, "claim", "confirmed")
        return self.authority.confirm_fenced(token, state)

    def confirm_term(self, action, state, worker, token, deadline):
        start = self.authority.now()
        remaining = min(deadline - time.monotonic(), token.valid_until - start)
        if remaining <= 0:
            raise AuthorityConflict("Fleet operation exceeded its leadership deadline")
        payload = {
            "action": action, "project": self.config["project"], "worker": worker,
            "epoch": state.epoch, "controller_term": token.term,
            "previous": state.owner if action == "claim" else None,
        }
        response = self.provider(payload, remaining)
        if (not isinstance(response, dict) or set(response) != {"epoch", "owner", "controller_term", "active"}
                or type(response["epoch"]) is not int or response["epoch"] != state.epoch
                or type(response["controller_term"]) is not int or response["controller_term"] != token.term
                or response["owner"] != worker or type(response["active"]) is not bool
                or (action != "fence" and response["active"] != (action == "ensure"))
                or (worker is None and response["active"])):
            raise LifecycleError("Fleet provider did not confirm the requested term and placement")
        if self.authority.now() >= token.valid_until:
            raise AuthorityConflict("Fleet operation outlived its leadership")

    def operate(self, action, preferred=None, term=None):
        if action == "status":
            state = self.placement()
            return {"epoch": state.epoch, "owner": state.owner, "target": state.target}
        if action not in ("ensure", "move", "sleep"):
            raise LifecycleError("Invalid fleet action")
        if action != "sleep" and preferred not in self.workers:
            raise LifecycleError("Unknown fleet worker")
        token = self.require_leadership(term)
        deadline = time.monotonic() + self.config["timeout_seconds"]
        state = self.placement()
        token = self.require_leadership(token.term)
        if action == "sleep":
            if state.target is not None:
                raise LifecycleError("Cannot suspend during an unconfirmed transfer")
            if state.owner is not None:
                self.confirm_term("sleep", state, state.owner, token, deadline)
            return None
        if state.target is None and (state.owner is None or (action == "move" and state.owner != preferred)):
            state = self.authority.record_intent(token, state, preferred)
            self.record(state.epoch, state.target, "transfer_intent", "recorded")
        if state.target is not None:
            if action == "move" and state.target != preferred:
                raise LifecycleError("Reconcile the recorded transfer before changing destination")
            state = self.claim(state, self.require_leadership(token.term), deadline)
        token = self.require_leadership(token.term)
        self.confirm_term("ensure", state, state.owner, token, deadline)
        self.require_leadership(token.term)
        return {"host": self.workers[state.owner], "epoch": state.epoch}


def quorum_project(config, directory, provider):
    options = config["authority"]
    required = {"endpoints", "cluster_id", "prefix", "controller", "ca_file", "cert_file", "key_file"}
    optional = {"lease_ttl_seconds", "lease_margin_seconds"}
    if (not isinstance(options, dict) or not required <= options.keys() <= required | optional
            or not isinstance(options["endpoints"], list)
            or any(not isinstance(endpoint, str) for endpoint in options["endpoints"])
            or any(not isinstance(options[field], str)
                   for field in required - {"endpoints", "cluster_id"})):
        raise LifecycleError("Invalid quorum authority configuration")
    for field in ("ca_file", "cert_file", "key_file"):
        path = Path(options[field])
        info = path.lstat() if path.is_absolute() else None
        if (info is None or not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or info.st_mode & 0o022
                or (field == "key_file" and info.st_mode & 0o077)):
            raise LifecycleError("Invalid quorum TLS file")
    context = ssl.create_default_context(cafile=options["ca_file"])
    context.load_cert_chain(options["cert_file"], options["key_file"])
    gateway = EtcdGateway(options["endpoints"], options["cluster_id"], context, timeout=2)
    authority = QuorumAuthority(gateway, options["prefix"], config["project"], options["controller"],
                                ttl=options.get("lease_ttl_seconds", 20),
                                margin=options.get("lease_margin_seconds", 3))
    return QuorumFleetProject(config, directory, provider, authority)
