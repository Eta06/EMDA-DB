"""Quorum placement primitives for the private Harbor fleet."""

from __future__ import annotations

import base64
from dataclasses import dataclass, replace
import http.client
import json
import re
import ssl
import time
from urllib.parse import urlsplit

from ebs_lifecycle import LifecycleError


class AuthorityConflict(LifecycleError):
    """The lease or placement changed before the transaction committed."""


@dataclass(frozen=True)
class Leadership:
    lease_id: int
    term: int
    valid_until: float


@dataclass(frozen=True)
class Placement:
    epoch: int = 0
    owner: str | None = None
    target: str | None = None
    revision: int = 0


def encode(value):
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def integer(value, *, bits=63, signed=False):
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,20}", value):
        value = int(value)
    lower = -(1 << bits) if signed else 0
    if type(value) is not int or not lower <= value < 1 << bits:
        raise LifecycleError("Invalid quorum response number")
    return value


class EtcdGateway:
    """Bounded mTLS requests to explicitly configured members of one cluster."""

    LIMIT = 16 * 1024

    def __init__(self, endpoints, cluster_id, context, timeout=3):
        self.endpoints = []
        for endpoint in endpoints:
            parsed = urlsplit(endpoint)
            if (parsed.scheme != "https" or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None
                    or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
                raise ValueError("Expected an HTTPS quorum endpoint")
            self.endpoints.append((parsed.hostname, parsed.port or 443))
        if len(self.endpoints) < 3 or len(self.endpoints) % 2 == 0 or len(set(self.endpoints)) != len(self.endpoints):
            raise ValueError("Expected an odd set of at least three distinct quorum endpoints")
        if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
            raise ValueError("Quorum TLS must verify the server identity")
        self.cluster_id = integer(cluster_id, bits=64)
        if self.cluster_id == 0 or not 0 < timeout <= 10:
            raise ValueError("Invalid quorum cluster identity or timeout")
        self.context = context
        self.timeout = timeout
        self.preferred = 0

    def __call__(self, path, payload):
        body = json.dumps(payload, separators=(",", ":")).encode("ascii")
        deadline = time.monotonic() + self.timeout
        first = self.preferred
        count = len(self.endpoints)
        for offset in range(count):
            index = (first + offset) % count
            host, port = self.endpoints[index]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            connection = http.client.HTTPSConnection(
                host, port, context=self.context, timeout=remaining / (count - offset)
            )
            try:
                try:
                    connection.connect()
                except OSError:
                    # A failed connection has not yet submitted a command.
                    continue
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                connection.sock.settimeout(left)
                connection.request("POST", path, body, {"Content-Type": "application/json"})
                with connection.getresponse() as response:
                    if response.status != 200:
                        raise LifecycleError("Quorum request was not confirmed")
                    if path == "/v3/lease/keepalive":
                        raw = response.readline(self.LIMIT + 1)
                    else:
                        raw = response.read(self.LIMIT + 1)
                if len(raw) > self.LIMIT or time.monotonic() >= deadline:
                    raise LifecycleError("Quorum response exceeded its bounds")
                value = json.loads(raw)
                if path == "/v3/lease/keepalive":
                    value = value["result"]
                if integer(value["header"]["cluster_id"], bits=64) != self.cluster_id:
                    raise LifecycleError("Unexpected quorum cluster identity")
                self.preferred = index
                return value
            except LifecycleError:
                self.preferred = (index + 1) % count
                raise
            except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError) as error:
                # The server may have applied a request whose reply was lost.
                self.preferred = (index + 1) % count
                raise LifecycleError("Quorum request outcome was not confirmed") from error
            finally:
                connection.close()
        raise LifecycleError("No quorum endpoint could be reached")


class QuorumAuthority:
    def __init__(self, request, prefix, project, controller, ttl=10, margin=3, now=time.monotonic):
        if not re.fullmatch(r"/[a-z0-9_-]+(?:/[a-z0-9_-]+)*", prefix) or len(prefix) > 64:
            raise ValueError("Invalid quorum namespace")
        if not all(re.fullmatch(r"[a-z0-9-]{1,48}", name) for name in (project, controller)):
            raise ValueError("Invalid quorum project or controller")
        if type(ttl) is not int or type(margin) is not int or not 2 <= margin < ttl <= 60:
            raise ValueError("Invalid quorum lease timing")
        self.request = request
        self.leader = encode(f"{prefix}/projects/{project}/leader")
        self.placement = encode(f"{prefix}/projects/{project}/placement")
        self.controller = controller
        self.ttl = ttl
        self.margin = margin
        self.now = now

    def _range(self, key):
        response = self.request("/v3/kv/range", {"key": key, "serializable": False})
        records = response.get("kvs", [])
        if not isinstance(records, list) or len(records) > 1:
            raise LifecycleError("Invalid quorum key lookup")
        if not records:
            return None
        record = records[0]
        if not isinstance(record, dict) or record.get("key") != key:
            raise LifecycleError("Unexpected quorum key")
        return record

    def _txn(self, compare, key, value, lease=0):
        body = {"key": key, "value": encode(value)}
        if lease:
            body["lease"] = str(lease)
        response = self.request("/v3/kv/txn", {
            "compare": compare, "success": [{"request_put": body}],
        })
        if response.get("succeeded") is not True:
            return None
        revision = integer(response["header"]["revision"])
        if revision == 0:
            raise LifecycleError("Invalid quorum transaction revision")
        return revision

    def acquire(self):
        start = self.now()
        grant = self.request("/v3/lease/grant", {"TTL": str(self.ttl)})
        lease_id = integer(grant["ID"], signed=True)
        if lease_id == 0:
            raise LifecycleError("Invalid quorum lease identity")
        acquired = False
        try:
            valid_until = self._expiry(start, grant["TTL"])
            term = self._txn([self._compare(self.leader, "CREATE", "create_revision", 0)],
                             self.leader, self.controller, lease_id)
            if term is not None and self.now() < valid_until:
                acquired = True
                return Leadership(lease_id, term, valid_until)
            if term is not None:
                raise AuthorityConflict("Leadership expired during acquisition")
            return None
        finally:
            if not acquired:
                self._revoke(lease_id)

    def renew(self, leadership):
        self._live(leadership)
        start = self.now()
        renewal = self.request("/v3/lease/keepalive", {"ID": str(leadership.lease_id)})
        if integer(renewal["ID"], signed=True) != leadership.lease_id:
            raise AuthorityConflict("Quorum renewed a different lease")
        record = self._range(self.leader)
        if (record is None or integer(record.get("lease", 0), signed=True) != leadership.lease_id
                or integer(record["create_revision"]) != leadership.term):
            raise AuthorityConflict("Controller no longer holds quorum leadership")
        return replace(leadership, valid_until=self._expiry(start, renewal.get("TTL", 0)))

    def release(self, leadership):
        self._revoke(leadership.lease_id)

    def _revoke(self, lease_id):
        try:
            self.request("/v3/lease/revoke", {"ID": str(lease_id)})
        except LifecycleError:
            # The lease expires without active renewal even if revoke is lost.
            pass

    def _expiry(self, start, ttl):
        expires = start + integer(ttl) - self.margin
        if self.now() >= expires:
            raise AuthorityConflict("Quorum leadership has expired")
        return expires

    def _live(self, leadership):
        if self.now() >= leadership.valid_until:
            raise AuthorityConflict("Quorum leadership has expired")

    @staticmethod
    def _compare(key, target, field, value):
        return {"key": key, "target": target, "result": "EQUAL", field: str(value)}

    def read(self):
        record = self._range(self.placement)
        if record is None:
            return Placement()
        try:
            data = json.loads(base64.b64decode(record["value"], validate=True))
            if (set(data) != {"version", "epoch", "owner", "target"} or type(data["version"]) is not int
                    or data["version"] != 1 or integer(record.get("lease", 0)) != 0):
                raise ValueError
            result = Placement(data["epoch"], data["owner"], data["target"], integer(record["mod_revision"]))
            self._validate(result)
        except (ValueError, TypeError, KeyError) as error:
            raise LifecycleError("Invalid durable quorum placement") from error
        if not result.revision or not result.epoch:
            raise LifecycleError("Invalid durable quorum placement")
        return result

    def record_intent(self, leadership, current, target):
        if current.target is not None or not target or target == current.owner:
            raise AuthorityConflict("Cannot replace a pending or unchanged placement")
        return self._write(leadership, current, replace(current, epoch=current.epoch + 1, target=target))

    def confirm_fenced(self, leadership, current):
        """Publish placement after the storage provider confirms writer fencing."""
        if current.target is None:
            raise AuthorityConflict("No pending placement to confirm")
        return self._write(leadership, current, replace(current, owner=current.target, target=None))

    @staticmethod
    def _validate(state):
        if (type(state.epoch) is not int or not 0 <= state.epoch < 1 << 63
                or any(worker is not None and (not isinstance(worker, str)
                       or not re.fullmatch(r"[a-z0-9-]{1,48}", worker))
                       for worker in (state.owner, state.target))
                or (state.epoch == 0) != (state.owner is None and state.target is None)
                or (state.target is not None and state.target == state.owner)):
            raise LifecycleError("Invalid quorum placement")

    def _write(self, leadership, current, updated):
        self._live(leadership)
        self._validate(updated)
        revision = self._txn([
            self._compare(self.leader, "CREATE", "create_revision", leadership.term),
            self._compare(self.leader, "LEASE", "lease", leadership.lease_id),
            self._compare(self.placement, "MOD", "mod_revision", current.revision),
        ], self.placement, json.dumps({"version": 1, "epoch": updated.epoch, "owner": updated.owner,
                                       "target": updated.target}, separators=(",", ":")))
        if revision is None:
            raise AuthorityConflict("Quorum leadership or placement changed")
        self._live(leadership)
        return replace(updated, revision=revision)
