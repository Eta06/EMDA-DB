"""Release drill for maximum-width KV commits over loopback hybrid TLS."""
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


class WideRecoveryTest(unittest.TestCase):
    def test_every_member_is_required(self):
        from unittest.mock import Mock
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
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cert, key = drill.generate_self_signed_tls(root / "tls", [])
            for profile in observer.PROFILES:
                for mode in ("truncated", "sent", "visible", "ack"):
                    with self.subTest(profile=profile, mode=mode):
                        self.restart(root, cert, key, profile, mode)

    def restart(self, root, cert, key, profile, mode):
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

        initial, pending = batch(0, 0), batch(32, 1)
        with ExitStack() as stack:
            writer = stack.enter_context(subprocess.Popen(
                [binary, config], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, umask=0o077))
            stack.callback(lambda: writer.kill() if writer.poll() is None else None)
            client = connect(drill.wait_ready_port(writer))
            with client.open_session() as session:
                observer.check_profile(session, profile)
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
                self.assertEqual(writer.wait(timeout=10), -signal.SIGKILL)

        with ExitStack() as stack:
            _, port = drill.start_server(stack, binary, config, project, [])
            with connect(port).open_session() as session:
                observer.check_profile(session, profile)
                result = verify(session, initial, pending, mode)
                expected = initial if result == "before" else {**initial, **pending}
                for k in sorted(initial.keys() | pending.keys()):
                    self.assertEqual(session.kv_get(k), expected.get(k))
                fresh = batch(0, 2)
                session.kv_put_many(list(fresh.items()))
                self.assertEqual(session.kv_get_many(list(fresh)), list(fresh.values()))
        print(f"{profile} {mode} recovered {result}", file=sys.stderr)
