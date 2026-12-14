"""Release drill for maximum-width and maximum-frame KV commits over loopback hybrid TLS."""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import durability_observer as observer
import upgrade_drill as drill


def batch(start, revision):
    return {
        f"wide/{i:03}": hashlib.shake_256(f"{revision}/{i}".encode()).digest(1024)
        for i in range(start, start + 64)
    }


def verify(session, initial, pending, mode):
    complete = {**initial, **pending}
    keys = sorted(complete)
    actual = {}
    for start in range(0, len(keys), 64):
        chunk = keys[start:start + 64]
        values = session.kv_get_many(chunk)
        if len(values) != len(chunk):
            raise ValueError("incomplete response")
        actual.update((k, v) for k, v in zip(chunk, values) if v is not None)
    if actual == initial and mode in ("truncated", "sent"):
        result = "before"
    elif actual == complete and mode in ("sent", "visible", "ack"):
        result = "after"
    else:
        raise ValueError("lost acknowledged data, torn group or unexpected commit")
    if session.kv_keys(limit=128) != {"keys": sorted(actual), "next_after": None}:
        raise ValueError("recovered key listing disagrees with values")
    return result


def point_outcome(actual, before, after, mode):
    if actual == before and mode in ("truncated", "sent"):
        return "before"
    if actual == after and mode in ("sent", "visible", "ack"):
        return "after"
    raise ValueError("lost acknowledged data, torn point PUT or unexpected commit")


class WideRecoveryTest(unittest.TestCase):
    def test_point_cut_boundaries(self):
        before, after = b"old-value", b"new-value"
        for mode in ("truncated", "sent", "visible", "ack"):
            for bad in (None, b"", after[:-1], before + after, before[:1] + after[1:]):
                with self.subTest(mode=mode, bad=bad), self.assertRaises(ValueError):
                    point_outcome(bad, before, after, mode)
            if mode in ("truncated", "sent"):
                self.assertEqual(point_outcome(before, before, after, mode), "before")
            else:
                with self.assertRaises(ValueError):
                    point_outcome(before, before, after, mode)
            if mode == "truncated":
                with self.assertRaises(ValueError):
                    point_outcome(after, before, after, mode)
            else:
                self.assertEqual(point_outcome(after, before, after, mode), "after")

    def test_every_member_is_required(self):
        session = Mock()
        initial, pending = batch(0, 0), batch(32, 1)
        complete = {**initial, **pending}
        state = initial.copy()
        session.kv_get_many.side_effect = lambda keys: [state.get(k) for k in keys]
        session.kv_keys.side_effect = lambda **kw: {"keys": sorted(state), "next_after": None}
        self.assertEqual(verify(session, initial, pending, "sent"), "before")
        with self.assertRaises(ValueError):
            verify(session, initial, pending, "ack")
        state.update(pending)
        self.assertEqual(verify(session, initial, pending, "sent"), "after")
        with self.assertRaises(ValueError):
            verify(session, initial, pending, "truncated")
        for key in complete:
            with self.subTest(key=key), self.assertRaises(ValueError):
                if key in pending and key in initial:
                    state[key] = initial[key]
                else:
                    del state[key]
                verify(session, initial, pending, "sent")
            state[key] = complete[key]

    @unittest.skipUnless(os.environ.get("EMDA_SERVER") and sys.version_info >= (3, 15),
                         "set EMDA_SERVER and use Python 3.15 for private TLS")
    def test_tls_wide_restart(self):
        self.run_modes(point=False)

    @unittest.skipUnless(os.environ.get("EMDA_SERVER") and sys.version_info >= (3, 15),
                         "set EMDA_SERVER and use Python 3.15 for private TLS")
    def test_tls_point_restart(self):
        self.run_modes(point=True)

    def run_modes(self, *, point):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cert, key = drill.generate_self_signed_tls(root / "tls", [])
            for profile in observer.PROFILES:
                for mode in ("truncated", "sent", "visible", "ack"):
                    with self.subTest(profile=profile, mode=mode):
                        self.restart(root, cert, key, profile, mode, point=point)

    def restart(self, root, cert, key, profile, mode, *, point):
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        project = f"durability-test-{profile}-{mode}"
        token = secrets.token_hex(32)
        spec = drill.build_project_spec(project, token,
            economy_bytes=16 << 20 if profile == "economy" else None)
        config = drill.write_server_config(root / (project + ".json"),
            data_root=drill.make_private_dir(root / project), tls_cert=cert, tls_key=key,
            projects=[spec])

        def connect(port):
            return drill.make_client(observer.sdk, port=port, project=project, token=token, ca_file=cert)

        with ExitStack() as stack:
            writer = stack.enter_context(subprocess.Popen(
                [binary, config], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, umask=0o077))
            stack.callback(lambda: writer.kill() if writer.poll() is None else None)
            client = connect(drill.wait_ready_port(writer))
            with client.open_session() as session:
                observer.check_profile(session, profile)
                if point:
                    name, before, after = self.point_cut(client, session, writer, mode)
                else:
                    initial, pending = batch(0, 0), batch(32, 1)
                    self.batch_cut(client, session, writer, initial, pending, mode)
                self.assertEqual(writer.wait(timeout=10), -signal.SIGKILL)

        with ExitStack() as stack:
            _, port = drill.start_server(stack, binary, config, project, [])
            with connect(port).open_session() as session:
                observer.check_profile(session, profile)
                if point:
                    actual = session.kv_get(name)
                    result = point_outcome(actual, before, after, mode)
                    self.assertEqual(session.kv_get("control"), b"retained")
                    self.assertEqual(session.kv_keys(), {"keys": ["control", name], "next_after": None})
                    fresh = hashlib.shake_256(b"fresh").digest(len(before))
                    session.kv_put(name, fresh)
                    self.assertTrue(session.kv_get(name) == fresh, "fresh point PUT did not persist")
                    print(f"{profile} point {mode} recovered {result}", file=sys.stderr)
                    return
                result = verify(session, initial, pending, mode)
                expected = initial if result == "before" else {**initial, **pending}
                for k in sorted(initial.keys() | pending.keys()):
                    self.assertEqual(session.kv_get(k), expected.get(k))
                fresh = batch(0, 2)
                session.kv_put_many(list(fresh.items()))
                self.assertEqual(session.kv_get_many(list(fresh)), list(fresh.values()))
        print(f"{profile} {mode} recovered {result}", file=sys.stderr)

    def batch_cut(self, client, session, writer, initial, pending, mode):
        session.kv_put_many(list(initial.items()))
        if mode == "ack":
            session.kv_put_many(list(pending.items()))
        else:
            # Cut at the frame boundary without waiting for a reply.
            op = observer.sdk._kv_put_many_operation(list(pending.items()))
            frame = client._encode_request(op, None)
            session._stream.sendall(frame[:-1] if mode == "truncated" else frame)
            if mode == "visible":
                # The writer still hasn't read a reply. Confirm publication
                # independently so this cut must recover the full batch.
                deadline = time.monotonic() + 5
                with client.open_session() as reader:
                    while True:
                        observed = reader.kv_get_many(list(pending))
                        if observed == list(pending.values()):
                            break
                        self.assertEqual(observed, [initial.get(k) for k in pending])
                        self.assertLess(time.monotonic(), deadline)
        writer.kill()

    def point_cut(self, client, session, writer, mode):
        # Vary key parity so the hex value fills the frame exactly, including
        # the current credentials and escaped UTF-8 key in the JSON envelope.
        name = 'point/🐈/"'
        empty = client._encode_request({"op": "kv_put", "key": name, "value_hex": ""}, None)
        remaining = observer.sdk.MAX_FRAME_BYTES + 4 - len(empty)
        name += "x" * (remaining % 2)
        size = remaining // 2
        before = hashlib.shake_256(b"before").digest(size)
        after = hashlib.shake_256(b"after").digest(size)
        session.kv_put("control", b"retained")
        session.kv_put(name, before)
        with self.assertRaisesRegex(ValueError, "frame limit"):
            session.kv_put(name, after + b"x")

        # Exercise the typed SDK encoder and ACK checks. Withhold the last
        # byte only in the truncated case. In unread cases kill the process
        # before consuming any reply and present EOF to the SDK.
        stream = session._stream
        proxy = Mock(wraps=stream)
        session._stream = proxy

        def send(frame):
            self.assertEqual(len(frame), observer.sdk.MAX_FRAME_BYTES + 4)
            self.assertEqual(int.from_bytes(frame[:4], "big"), observer.sdk.MAX_FRAME_BYTES)
            stream.sendall(frame[:-1] if mode == "truncated" else frame)

        def interrupt(_buffer):
            if mode == "visible":
                deadline = time.monotonic() + 5
                with client.open_session() as reader:
                    while True:
                        value = reader.kv_get(name)
                        if value == after:
                            break
                        self.assertTrue(value == before, "unexpected value during publication")
                        self.assertLess(time.monotonic(), deadline)
            writer.kill()
            return 0

        proxy.sendall.side_effect = send
        if mode == "ack":
            session.kv_put(name, after)
            writer.kill()
        else:
            proxy.recv_into.side_effect = interrupt
            with self.assertRaises(observer.sdk.ResponseUnknownError):
                session.kv_put(name, after)
            proxy.recv_into.assert_called_once()
            with self.assertRaises(observer.sdk.ConnectError):
                session.kv_get(name)
        proxy.sendall.assert_called_once()
        return name, before, after
