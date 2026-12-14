"""Linux loopback drill with real TLS workers and a process-local ownership provider.

Run only inside a disposable network namespace with no external interfaces.
The directory is shared by successive worker processes. There is no cloud
volume, hardware fencing, host partition or consensus in this fixture.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import selectors
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

import upgrade_drill as drill
from sdk_upgrade_matrix import ROOT, launch_ingress

sys.path.insert(0, str(ROOT / "deploy/harbor"))
import route
from fleet_lifecycle import FleetProject, LifecycleError, request_routed_move

SDK = drill.load_sdk(ROOT)
PORT = 18120
BURSTS = 12
NOISY_CLIENTS = 7


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class Tenant:
    def __init__(self, root, binary, index, stack):
        self.name = f"t{index}"
        self.token = secrets.token_hex(32)
        self.binary = binary
        self.root = root
        self.dir = drill.make_private_dir(root / f"state{index}")
        self.control = self.dir / "control"
        self.cert = root / "tls/cert.pem"
        self.spec = drill.build_project_spec(self.name, self.token)
        self.reader_token = secrets.token_hex(32)
        self.spec["credentials"].append(dict(
            id="restricted", role="read", expires_unix_seconds=drill.EXPIRES_FAR_FUTURE,
            token_sha256=hashlib.sha256(bytes.fromhex(self.reader_token)).hexdigest(),
            scope=dict(kv_prefixes={"items": "read", "handoff/": "read"},
                       document_collections={"items": "read", "handoff": "read"},
                       sql_tables={"items": "read", "handoff": "read"},
                       sql_row_filters={"items": {"column": "tenant", "equals": self.name}})))
        self.writer_token = secrets.token_hex(32)
        self.spec["credentials"].append(dict(
            id="batch-writer", role="write", expires_unix_seconds=drill.EXPIRES_FAR_FUTURE,
            token_sha256=hashlib.sha256(bytes.fromhex(self.writer_token)).hexdigest(),
            scope=dict(kv_prefixes={"batch/": "write_only", "handoff/": "write_only"})))
        if index % 2:
            self.spec.update(economy_data_bytes=16 << 20, economy_sql=True, economy_documents=True)
        self.workers = {"alpha": f"127.1.{index}.1", "beta": f"127.1.{index}.2"}
        self.owner = None
        self.epoch = 0
        self.proc = None
        self.starts = []
        self.wake_gate = None
        self.fault = None
        self.audit = []
        self.provider_calls = 0
        self.scope_checks = []
        self.config = dict(project=self.name, workers=self.workers, timeout_seconds=8)
        self.settings = dict(preferred_worker="alpha", port=PORT, max_connections=12,
                             connection_seconds=8, ready_timeout_seconds=3, idle_seconds=1)
        self.router = route.Route(self.controller(), self.settings, self.healthy)
        self.path = root / self.name
        stack.callback(self.stop)
        server = stack.enter_context(route.Server(str(self.path), self.router))
        thread = threading.Thread(target=server.serve_forever, args=(.05,))
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        stack.enter_context(route.control_server(self.control, self.router))

    def controller(self):
        return FleetProject(self.config, self.dir, self.provide, lambda *args: self.audit.append(args))

    def stop(self):
        if self.proc is not None:
            drill.stop_server(self.proc, self.name)
            self.proc = None

    def crash(self):
        require(self.proc is not None and self.proc.poll() is None, "no live worker")
        self.proc.kill()
        require(self.proc.wait(timeout=5) == -signal.SIGKILL, "unexpected worker exit")
        self.proc.stdout.close()
        self.proc = None

    def start(self, worker):
        require(self.proc is None and worker == self.owner, "attempt to overlap owners")
        if self.wake_gate is not None:
            # Require every idle project to reach its provider before any starts.
            self.wake_gate.wait(timeout=4)
        config = drill.write_server_config(self.dir / "server.json",
            data_root=drill.make_private_dir(self.dir / "data"), tls_cert=self.cert,
            tls_key=self.root / "tls/key.pem", projects=[self.spec])
        settings = json.loads(config.read_text())
        if worker == "beta":
            # Only the destination drops these grants. Ingress continues to permit them.
            reader = next(c for c in settings["projects"][0]["credentials"] if c["id"] == "restricted")
            del reader["scope"]["kv_prefixes"]["handoff/"]
            del reader["scope"]["document_collections"]["handoff"]
            del reader["scope"]["sql_tables"]["handoff"]
            writer = next(c for c in settings["projects"][0]["credentials"] if c["id"] == "batch-writer")
            del writer["scope"]["kv_prefixes"]["handoff/"]
        settings["bind"] = f"{self.workers[worker]}:{self.settings['port']}"
        config.write_text(json.dumps(settings))
        self.proc = subprocess.Popen([self.binary, config], stdout=subprocess.PIPE,
                                     text=True, umask=0o077)
        with selectors.DefaultSelector() as selector:
            selector.register(self.proc.stdout, selectors.EVENT_READ)
            require(selector.select(5), "worker startup timeout")
            require(self.proc.stdout.readline().strip() == "READY " + settings["bind"],
                    "unexpected worker address")
        self.starts.append([worker, self.epoch, self.proc.pid])

    def provide(self, request, timeout):
        self.provider_calls += 1
        action, owner, epoch = (request[k] for k in ("action", "worker", "epoch"))
        require(request["project"] == self.name and timeout > 0, "misrouted provider call")
        if action == "claim":
            require(self.proc is None, "claim before old process exit")
            if epoch == self.epoch + 1 and request["previous"] == self.owner:
                self.epoch, self.owner = epoch, owner
            require((epoch, owner) == (self.epoch, self.owner), "claim changed identity")
            if self.fault == "lost-claim":
                raise LifecycleError("injected loss of the claim reply")
        else:
            require((epoch, owner) == (self.epoch, self.owner), "stale owner")
            if action == "sleep":
                self.stop()
            elif action == "ensure":
                if self.proc is None:
                    self.start(owner)
            else:
                raise RuntimeError("unexpected action")
        return dict(owner=owner, epoch=epoch, active=self.proc is not None)

    def healthy(self, endpoint, timeout):
        require(endpoint == (self.workers[self.owner], self.settings["port"]), "wrong readiness destination")
        client = SDK.Client(host=endpoint[0], port=endpoint[1], server_name="localhost",
                            project=self.name, credential="operator", token=self.token,
                            ca_file=str(self.cert), timeout=timeout)
        return client.project_status()["storage"] == "open"

    def client(self, port, token=None):
        return drill.make_client(SDK, port=port, project=self.name,
                                 token=token or self.token, ca_file=self.cert)

    def reader(self, port):
        return SDK.Client(host="127.0.0.1", port=port, server_name="localhost",
                          project=self.name, credential="restricted", token=self.reader_token,
                          ca_file=str(self.cert), timeout=5)

    def writer(self, port):
        return SDK.Client(host="127.0.0.1", port=port, server_name="localhost",
                          project=self.name, credential="batch-writer", token=self.writer_token,
                          ca_file=str(self.cert), timeout=5)

    def batch(self, rev):
        tag = f"{self.name}/{rev}".encode()
        return [("batch/a", tag), ("handoff/b", b"_" + tag), ("batch/empty", b"")]

    def verify_batch(self, admin, rev):
        keys, values = zip(*self.batch(rev))
        actual = admin.kv_get_many([*keys, "batch/denied", "batch/pending"])
        require(actual == [*values, None, None], "partial, misrouted or unauthorized atomic write")

    def check_handoff_data(self, session, *, allowed):
        def document():
            return session.document_get("handoff", "1")

        def sql():
            return session.sql_read("SELECT tag FROM handoff WHERE id=1")

        if allowed:
            require(document() == {"tag": self.name}, "wrong handoff document")
            require(sql()["rows"] == [[self.name]], "wrong handoff SQL row")
        else:
            forbidden(document)
            forbidden(sql)

    def verify_scope(self, session, admin, rev, owner):
        require(self.owner == owner, "unexpected owner during scope check")
        tag = f"{self.name}/{rev}"
        require(session.kv_get_many(["items", "items/missing", "items"]) ==
                [tag.encode(), None, tag.encode()], "scoped KV mismatch")
        require(session.document_get("items", "1") == {"tag": tag}, "scoped document mismatch")
        require(session.sql_read("SELECT tag FROM items")["rows"] == [[tag]], "SQL row filter mismatch")
        handoff = ["items", "handoff/marker"]
        if owner == "beta":
            forbidden(lambda: session.kv_get_many(handoff))
        else:
            require(session.kv_get_many(handoff) == [tag.encode(), self.name.encode()],
                    "original worker grant missing")
        self.check_handoff_data(session, allowed=owner != "beta")
        forbidden(lambda: session.kv_get_many(["items"] * 63 + ["private"]))
        forbidden(lambda: session.document_get("private", "1"))
        forbidden(lambda: session.kv_compare_put("items", tag.encode(), b"denied"))
        forbidden(lambda: session.document_replace("items", "1", {"tag": "denied"}))
        forbidden(lambda: session.sql("UPDATE items SET tag='denied' WHERE id=1"))
        require(session.kv_get("items") == tag.encode(), "session failed after refusals")
        hidden = f"{self.name}/hidden"
        with admin.open_session() as full:
            self.check_handoff_data(full, allowed=True)
            require(full.sql_read("SELECT tag FROM items ORDER BY id")["rows"] ==
                    [[tag], [hidden]], "missing control row or unauthorized SQL change")
            require(full.document_get("items", "1") == {"tag": tag}, "unauthorized document change")
            require(full.kv_get_many(["items", "handoff/marker", "private"]) ==
                    [tag.encode(), self.name.encode(), hidden.encode()], "unauthorized KV change")
            require(full.document_get("private", "1") == {"tag": hidden}, "missing private document")
        self.scope_checks.append(dict(owner=owner, epoch=self.epoch, revision=rev,
                                      generation=len(self.starts), handoff_read=owner != "beta",
                                      handoff_document_read=owner != "beta", handoff_sql_read=owner != "beta"))

    def move(self, target):
        return request_routed_move(self.control, self.name, target, 12)

    def verify(self, client, rev):
        expected = f"{self.name}/{rev}"
        with client.open_session() as s:
            require(s.kv_get("items") == expected.encode(), "KV mismatch")
            require(s.document_get("items", "1") == {"tag": expected}, "document mismatch")
            require(s.sql_read("SELECT tag FROM items WHERE id=1")["rows"] == [[expected]],
                    "SQL mismatch")

    def write(self, client, rev):
        tag = f"{self.name}/{rev}"
        with client.open_session() as s:
            if rev == 0:
                s.document_create("items", {"fields": []})
                s.document_insert("items", "1", {"tag": tag})
                hidden = f"{self.name}/hidden"
                s.document_create("private", {"fields": []})
                s.document_insert("private", "1", {"tag": hidden})
                s.sql("CREATE TABLE items (id INTEGER PRIMARY KEY, tenant TEXT, tag TEXT)")
                s.sql("INSERT INTO items VALUES (1, ?, ?), (2, 'other', ?)", [self.name, tag, hidden])
                s.kv_put("private", hidden.encode())
                s.document_create("handoff", {"fields": []})
                s.document_insert("handoff", "1", {"tag": self.name})
                s.sql("CREATE TABLE handoff (id INTEGER PRIMARY KEY, tag TEXT)")
                s.sql("INSERT INTO handoff VALUES (1, ?)", [self.name])
                s.kv_put("handoff/marker", self.name.encode())
                s.kv_compare_put("items", None, tag.encode())
            else:
                s.document_replace("items", "1", {"tag": tag})
                s.sql("UPDATE items SET tag=? WHERE id=1", [tag])
                s.kv_compare_put("items", f"{self.name}/{rev-1}".encode(), tag.encode())
        self.verify(client, rev)


def forbidden(operation):
    try:
        operation()
    except SDK.ServerError as exc:
        require(exc.code == "forbidden", f"expected forbidden, received {exc.code}")
        return
    raise RuntimeError("restricted operation unexpectedly succeeded")


def idle_refusals(tenant, port):
    """After a move and idle stop, forbid every request before routing."""
    starts = len(tenant.starts)
    audit = len(tenant.audit)
    calls = tenant.provider_calls
    with tenant.writer(port).open_session() as writer:
        checks = {
            "write": lambda: writer.kv_put_many(
                [("batch/a", b"denied")] +
                [(f"batch/refused/{i}", b"x" * 1024) for i in range(62)] +
                [("outside/refused", b"denied")]),
            "read": lambda: writer.kv_get_many(["batch/a"] * 64),
            "document": lambda: writer.document_get("items", "1"),
            "sql": lambda: writer.sql_read("SELECT * FROM items"),
            "status": writer.project_status,
            "usage": writer.project_usage,
            "wake": writer.project_wake,
            "reclaim": lambda: writer.request({"op": "economy_reclaim", "grant_bytes": 0}),
        }
        for name, call in checks.items():
            forbidden(call)
            require(len(tenant.starts) == starts and len(tenant.audit) == audit
                    and tenant.provider_calls == calls
                    and tenant.proc is None and tenant.router.endpoint is None,
                    f"{name}: denied request disturbed idle project")
    return dict(operations=list(checks), provider_calls=tenant.provider_calls - calls,
                starts=len(tenant.starts) - starts)


def wide_write(tenant, port):
    entries = [(f"batch/wake/{i}", hashlib.shake_256(f"{tenant.name}/{i}".encode()).digest(1024))
               for i in range(64)]
    writer = tenant.writer(port)
    start = time.monotonic()
    writer.kv_put_many(entries)
    elapsed = time.monotonic() - start
    with tenant.client(port).open_session() as admin:
        require(admin.kv_get_many([k for k, _ in entries]) == [v for _, v in entries],
                "wrong tenant or incomplete wake write")
        keys = ["batch/a", *[f"batch/refused/{i}" for i in range(62)], "outside/refused"]
        require(admin.kv_get_many(keys) == [tenant.batch(2)[0][1]] + [None] * 63,
                "partial denied write after wake")
    return dict(verified=len(entries), elapsed_ms=round(elapsed * 1000, 3))


def refused_move(tenant, target):
    try:
        tenant.move(target)
    except LifecycleError:
        return
    raise RuntimeError("unexpected transfer success")


def exercise(tenant, port, gate):
    client = tenant.client(port)
    gate.wait(timeout=15)
    start = time.monotonic()
    tenant.write(client, 0)
    cold_ms = round((time.monotonic() - start) * 1000, 2)
    require(tenant.owner == "alpha" and tenant.epoch == 1, "initial claim")
    # Hold the same ingress session through both moves and process loss.
    with (tenant.reader(port).open_session() as reader,
          tenant.writer(port).open_session() as writer):
        tenant.verify_scope(reader, client, 0, "alpha")
        writer.kv_put_many(tenant.batch(0))
        forbidden(lambda: writer.kv_get("batch/a"))
        tenant.verify_batch(client, 0)
        transfer(tenant, client, reader, writer, port)
    return dict(project=tenant.name, cold_seed_ms=cold_ms, starts=tenant.starts, audit=tenant.audit,
                profile="economy" if "economy_data_bytes" in tenant.spec else "ordinary",
                scope_checks=tenant.scope_checks, atomic_transfer=True)


def transfer(tenant, client, reader, writer, port):
    tenant.fault = "lost-claim"
    refused_move(tenant, "beta")
    require(tenant.proc is None and tenant.router.endpoint is None, "stale endpoint")
    # Rebuild the controller from disk, leaving the provider at the claimed epoch.
    with tenant.router.lock:
        tenant.router.project = tenant.controller()
        require(tenant.router.project.read() == dict(owner="alpha", target="beta", epoch=2),
                "lost durable intent")
    refused_move(tenant, "alpha")
    try:
        client.kv_put("items", b"not acknowledged")
    except SDK.ServerError as exc:
        require(exc.code == "unavailable", "ambiguous refusal")
    else:
        raise RuntimeError("routed traffic without a confirmed claim")
    # The ingress session opened under the old owner must not bypass a pending claim.
    try:
        reader.kv_get_many(["items", "handoff/marker"])
    except SDK.ServerError as exc:
        require(exc.code == "unavailable", "wrong pending-claim read refusal")
    else:
        raise RuntimeError("scoped read before claim confirmation")
    try:
        writer.kv_put_many([("batch/pending", b"x"), ("batch/a", b"pending")])
    except SDK.ServerError as exc:
        require(exc.code == "unavailable", "wrong pending-claim write refusal")
    else:
        raise RuntimeError("atomic write before claim confirmation")
    require(tenant.proc is None, "worker started before confirmation")
    tenant.fault = None
    for _ in range(2):
        require(tenant.move("beta") == dict(owner="beta", epoch=2), "claim retry")
    require(len(tenant.starts) == 2, "duplicate worker start")
    tenant.verify(client, 0)
    tenant.verify_batch(client, 0)
    # Only the last key loses its grant at the destination. Verify that
    # neither a new key nor the earlier overwrite slipped through.
    forbidden(lambda: writer.kv_put_many([
        ("batch/denied", b"x"), ("batch/a", b"denied"), ("handoff/b", b"denied")]))
    tenant.verify_batch(client, 0)
    tenant.write(client, 1)
    tenant.verify_scope(reader, client, 1, "beta")
    # Exercise the writer just before the drain so unrelated document
    # and SQL checks do not consume its idle budget across both moves.
    writer.kv_put_many([("batch/a", b"beta"), ("batch/empty", b"beta")])
    require(client.kv_get_many(["batch/a", "batch/empty"]) == [b"beta", b"beta"],
            "destination refused retained writer permission")
    # The admitted connection must drain before a planned move can stop beta.
    with ThreadPoolExecutor(1) as pool:
        # Hold an authenticated request channel to the router across the
        # drain. Ingress normally forwards one frame per worker connection.
        context = SDK._tls_context(str(tenant.cert), session=True)
        with socket.socket(socket.AF_UNIX) as sock, ExitStack() as stack:
            sock.settimeout(5)
            sock.connect(str(tenant.path))
            stream = stack.enter_context(context.wrap_socket(sock, server_hostname="localhost"))
            require(stream.selected_alpn_protocol() == SDK._SESSION_ALPN, "missing session")
            session = stack.enter_context(SDK.Session(client, stream))
            future = pool.submit(tenant.move, "alpha")
            deadline = time.monotonic() + 4
            while not tenant.router.moving and time.monotonic() < deadline:
                time.sleep(.005)
            require(tenant.router.moving and tenant.proc.poll() is None
                    and tenant.owner == "beta", "did not drain")
            session.kv_compare_put("drain", None, tenant.name.encode())
        require(future.result(timeout=12) == dict(owner="alpha", epoch=3), "return move")
    # Check the restored grant on the original session immediately.
    # Idle sessions expire after one second. Use a new session for the
    # independent crash probe after the document and SQL checks.
    require(client.kv_get_many(["batch/a", "batch/empty"]) == [b"beta", b"beta"],
            "return move lost destination batch")
    writer.kv_put_many(tenant.batch(1))
    tenant.verify_scope(reader, client, 1, "alpha")
    tenant.verify_batch(client, 1)
    tenant.verify(client, 1)
    require(client.kv_get("drain") == tenant.name.encode(), "drain lost a committed write")
    tenant.write(client, 2)
    tenant.writer(port).kv_put_many(tenant.batch(2))
    tenant.crash()
    try:
        client.kv_get("items")
    except SDK.ServerError as exc:
        require(exc.code == "unavailable", "unexpected stale endpoint error")
    else:
        raise RuntimeError("dead worker answered")
    require(tenant.router.endpoint is None, "dead endpoint retained")
    tenant.verify(client, 2)
    tenant.verify_batch(client, 2)
    require(client.kv_get("drain") == tenant.name.encode(), "process loss lost the drain write")
    tenant.verify_scope(reader, client, 2, "alpha")


def burst(tenant, port, noisy, lane, gate):
    client = tenant.client(port)
    writes = {}
    for index in range(BURSTS):
        key = f"burst/{noisy}/{lane}/{index}"
        value = f"{tenant.name}/{key}".encode()
        gate.wait(timeout=8)
        start = time.monotonic()
        try:
            client.kv_compare_put(key, None, value)
        except SDK.ServerError as exc:
            require(exc.code == "busy" and tenant.name == noisy,
                    f"{tenant.name}: unexpected {exc.code} in burst {index}")
            value = None
        writes[key] = value
        if index == 0:
            first_ms = round((time.monotonic() - start) * 1000, 2)
    return writes, first_ms


def verify_burst(tenant, port, noisy, attempts):
    writes = {key: value for batch, _ in attempts for key, value in batch.items()}
    clients = NOISY_CLIENTS if tenant.name == noisy else 1
    require(len(writes) == clients * BURSTS, "incomplete burst accounting")
    busy = sum(value is None for value in writes.values())
    require((busy > 0) == (clients > 1), f"{tenant.name}: unexpected busy count {busy}")
    for index in range(BURSTS):
        require(any(writes[f"burst/{noisy}/{lane}/{index}"] is not None for lane in range(clients)),
                f"{tenant.name}: no progress in burst {index}")
    with tenant.client(port).open_session() as session:
        for key, expected in writes.items():
            require(session.kv_get(key) == expected, f"{tenant.name}: wrong result for {key}")
    return dict(noisy_project=noisy, clients=clients, attempted=len(writes), busy=busy,
                acknowledged=len(writes) - busy, verified=len(writes),
                first_burst_ms=[ms for _, ms in attempts])


def overload(tenants, port):
    """Synchronize one cold and one warm series, rotating the noisy project."""
    starts = [len(t.starts) for t in tenants]
    reports = {t.name: [] for t in tenants}
    wake_gate = threading.Barrier(len(tenants))
    for t in tenants:
        require(t.proc is None and t.router.endpoint is None, "expected idle project")
        t.wake_gate = wake_gate
    # Stay below ingress's 16-connection cap. Each route has one in-flight slot.
    count = len(tenants) + NOISY_CLIENTS - 1
    with ThreadPoolExecutor(count) as pool:
        for noisy in tenants[:2]:
            gate = threading.Barrier(count)
            batches = {t: [pool.submit(burst, t, port, noisy.name, lane, gate)
                           for lane in range(NOISY_CLIENTS if t is noisy else 1)] for t in tenants}
            try:
                attempts = {t: [job.result() for job in jobs] for t, jobs in batches.items()}
            finally:
                gate.abort()
                wake_gate.abort()
                for t in tenants:
                    t.wake_gate = None
            checks = [pool.submit(verify_burst, t, port, noisy.name, attempts[t]) for t in tenants]
            for t, check in zip(tenants, checks):
                reports[t.name].append(check.result())
    for t, before in zip(tenants, starts):
        require(len(t.starts) == before + 1 and t.proc is not None and t.proc.poll() is None
                and t.starts[-1] == [t.owner, t.epoch, t.proc.pid], "unexpected wake generation")
    return reports


def stalled_reply(tenant, neighbor, port):
    """Fill one ingress send queue, leaving the worker and router free."""
    client = tenant.client(port)
    value = b"z" * (96 * 1024)
    client.kv_put("bulk", value)
    context = SDK._tls_context(str(tenant.cert), session=True)
    with socket.socket() as raw:
        raw.settimeout(4)
        raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        raw.connect(("127.0.0.1", port))
        peer_port = raw.getsockname()[1]
        with context.wrap_socket(raw, server_hostname="localhost") as stream:
            require(stream.selected_alpn_protocol() == SDK._SESSION_ALPN, "missing session")
            # Deliberately queue read-only frames without consuming replies.
            frame = client._encode_request({"op": "kv_get", "key": "bulk"}, None)
            stream.sendall(frame * 64)
            local = f"0100007F:{port:04X}"
            peer = f"0100007F:{peer_port:04X}"
            deadline = time.monotonic() + 3
            stable = None
            previous = None
            while True:
                rows = Path("/proc/net/tcp").read_text().splitlines()[1:]
                queued = next((int(f[4].split(":")[0], 16) for f in map(str.split, rows)
                               if f[1:4] == [local, peer, "01"]), 0)
                now = time.monotonic()
                if queued < len(value) or queued != previous or tenant.router.active:
                    stable = None
                elif stable is None:
                    stable = now
                elif now - stable > .08:
                    break
                previous = queued
                require(now < deadline, "no sustained downstream stall")
                time.sleep(.01)
            try:
                client.kv_get("bulk")
            except SDK.ServerError as exc:
                require(exc.code == "busy", "unexpected admission refusal")
            else:
                raise RuntimeError("project slot released during stalled TLS reply")
            require(neighbor.client(port).kv_get("drain") == neighbor.name.encode(),
                    "stalled tenant blocked its neighbor")
    # A transport abort must free the slot within the response deadline.
    deadline = time.monotonic() + 2
    while True:
        try:
            require(client.kv_get("bulk") == value, "data changed after stalled reply")
            break
        except SDK.ServerError as exc:
            require(exc.code == "busy" and time.monotonic() < deadline, "slot leaked")
            time.sleep(.02)
    return dict(tenant=tenant.name, queued_bytes=queued, refused="busy",
                neighbor=neighbor.name, recovered=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--tenants", type=int, default=8)
    parser.add_argument("--stalled-replies", action="store_true")
    parser.add_argument("--overload", action="store_true",
                        help="synchronize eight idle wakes and overload one ingress route at a time")
    args = parser.parse_args()
    if args.overload and args.tenants != 8:
        parser.error("--overload requires eight tenants")
    if not 2 <= args.tenants <= 8:
        parser.error("expected 2–8 tenants")
    if set(os.listdir("/sys/class/net")) != {"lo"}:
        parser.error("run in a dedicated container with --network=none")
    binary = args.binary.resolve(strict=True)
    with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
        root = Path(temp)
        ca, _ = drill.generate_self_signed_tls(root / "tls", [])
        tenants = [Tenant(root, binary, i, stack) for i in range(args.tenants)]
        routes = [dict(id=t.name, socket=str(t.path), server_name="localhost", ca_file=str(ca))
                  for t in tenants]
        # Preserve the original 16 connection slots for operator traffic
        # alongside two persistent scoped sessions per tenant.
        port = launch_ingress(stack, binary, root, ca, [t.spec for t in tenants], routes,
                              max_connections=16 + 2 * len(tenants))
        for i, t in enumerate(tenants):
            try:
                t.client(port, tenants[i-1].token).kv_get("items")
            except SDK.ServerError as exc:
                require(exc.code == "unauthorized", "wrong authorization result")
            else:
                raise RuntimeError("cross-project access")
            forbidden(lambda: t.writer(port).kv_put_many([("batch/denied", b"x"), ("private", b"x")]))
            with t.reader(port).open_session() as reader:
                forbidden(lambda: reader.kv_get_many(["items"] * 63 + ["private"]))
                forbidden(lambda: reader.document_get("private", "1"))
                forbidden(lambda: reader.sql_read("SELECT * FROM private"))
        require(not any(t.starts for t in tenants), "unexpected wake")
        gate = threading.Barrier(args.tenants)
        with ThreadPoolExecutor(args.tenants) as pool:
            results = list(pool.map(lambda t: exercise(t, port, gate), tenants))
        time.sleep(1.1)
        for t in tenants:
            t.router.sleep_if_idle()
            require(t.proc is None, "failed to suspend")
        with ThreadPoolExecutor(args.tenants) as pool:
            for row, checks in zip(results, pool.map(lambda t: idle_refusals(t, port), tenants)):
                row["idle_refusals"] = checks
        # A forwarded reply holds its slot through the TLS flush. An unrelated
        # session may still see busy just after the client receives that reply.
        # Reserve the single-slot configuration for the admission tests. No
        # transfer or authorization check may accept busy or retry a write.
        if args.stalled_replies or args.overload:
            limited = launch_ingress(
                stack, binary, drill.make_private_dir(root / "limited"), ca,
                [t.spec for t in tenants], [dict(route, max_in_flight=1) for route in routes],
                tls_key=root / "tls/key.pem",
            )
        if args.overload:
            reports = overload(tenants, limited)
            for row in results:
                row["overload"] = reports[row["project"]]
        with ThreadPoolExecutor(args.tenants) as pool:
            # Overload drives its own synchronized cold start. In the standard
            # release drill the scoped 64-entry write must wake every worker.
            gate = threading.Barrier(args.tenants)
            for t in tenants:
                t.wake_gate = None if args.overload else gate
            try:
                writes = list(pool.map(lambda t: wide_write(t, port), tenants))
            finally:
                gate.abort()
                for t in tenants:
                    t.wake_gate = None
            for row, write in zip(results, writes):
                row["wide_write"] = dict(write, cold=not args.overload)
            list(pool.map(lambda t: t.verify(t.client(port), 2), tenants))
        for t in tenants:
            require([(w, e) for w, e, _ in t.starts] ==
                    [("alpha", 1), ("beta", 2), ("alpha", 3), ("alpha", 3), ("alpha", 3)],
                    "wrong generations")
            require(t.router.project.read() == dict(owner="alpha", target=None, epoch=3),
                    "unexpected final intent")
            with t.reader(port).open_session() as reader:
                t.verify_scope(reader, t.client(port), 2, "alpha")
            require([(c["generation"], c["revision"]) for c in t.scope_checks] ==
                    [(1, 0), (2, 1), (3, 1), (4, 2), (5, 2)], "missing transfer scope check")
            t.verify_batch(t.client(port), 2)
            require(t.client(port).kv_get("drain") == t.name.encode(), "wake lost the drain write")
        if args.stalled_replies:
            for i in (0, 1):
                results[i]["stall"] = stalled_reply(tenants[i], tenants[1-i], limited)
    group = Path("/sys/fs/cgroup")
    events = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
    require(events["oom"] == events["oom_kill"] == "0", "out of memory")
    print(json.dumps(dict(binary=hashlib.sha256(binary.read_bytes()).hexdigest(),
                          peak_bytes=int((group / "memory.peak").read_text()),
                          memory_events=events, results=results), indent=2))


if __name__ == "__main__":
    main()
