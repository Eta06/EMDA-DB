"""Observer state-machine checks and an optional private loopback TLS restart."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import durability_observer as observer
import observer_process_drill as process
import power_cut_capture as host
import upgrade_drill as drill


class ObserverTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "oracle"
        self.run = observer.Run("durability-test-unit", "ordinary", "0" * 32, 2)
        self.session = Mock()
        self.session.project_usage.return_value = {"data": {}, "sql": {}}
        self.values = {}
        self.session.kv_get.side_effect = self.values.get
        self.session.kv_keys.side_effect = lambda **kw: {"keys": sorted(self.values), "next_after": None}

    def read(self):
        with observer.oracle(self.path, create=False) as journal:
            return observer.read_history(journal)

    def test_digest_rejects_loss_of_whole_records_before_opening_session(self):
        digest = hashlib.sha256()
        observer.record(self.session, self.run, self.path, digest=digest)
        self.assertEqual(digest.hexdigest(), hashlib.sha256(self.path.read_bytes()).hexdigest())
        # Removing an entire intent/ACK pair preserves all remaining line checksums.
        lines = self.path.read_bytes().splitlines(keepends=True)
        self.path.write_bytes(b"".join(lines[:-2]))
        self.assertEqual(self.read().acks, 5)
        flags = ["verify", "--host", "127.0.0.1", "--port", "1234", "--server-name", "localhost",
                 "--project", self.run.project, "--profile", self.run.profile, "--disposable-target",
                 "--credential", "observer", "--ca-file", "unused", "--oracle", str(self.path),
                 "--journal-sha256", digest.hexdigest()]
        with patch.dict(os.environ, EMDA_OBSERVER_TOKEN="0" * 64), patch.object(observer.sdk, "Client") as client:
            with self.assertRaisesRegex(observer.ObserverError, "independent record digest"):
                observer.main(flags)
            client.return_value.open_session.assert_not_called()

    def test_durable_order_and_verification(self):
        events = []
        def put(key, expected, value):
            self.assertIsNone(expected)
            self.assertNotIn(key, self.values)
            self.values[key] = value
            events.append("send")
        def delete(key, expected):
            self.assertEqual(self.values.pop(key), expected)
            events.append("send")
        self.session.kv_compare_put.side_effect = put
        self.session.kv_compare_delete.side_effect = delete
        sync = os.fsync
        def observe_sync(fd):
            sync(fd)
            events.append("sync")
        with patch.object(observer.os, "fsync", side_effect=observe_sync):
            result = observer.record(self.session, self.run, self.path)
        self.assertEqual(events, ["sync", "sync"] + ["sync", "send", "sync"] * 6)
        self.assertEqual(result, self.read())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(observer.verify(self.session, result),
                         dict(present=2, absent=2, ambiguous_state=None))
        for index in (0, 1):
            key, _, value = self.run.operation(index)
            self.values[key] = None if index == 0 else value
            with self.assertRaisesRegex(observer.ObserverError, "unexpected bytes"):
                observer.verify(self.session, result)
            self.values[self.run.operation(0)[0]] = self.run.operation(0)[2]

    def test_process_drill_requires_transport_loss_and_complete_outcome(self):
        run = observer.Run(self.run.project, "ordinary", self.run.run_id, 128)
        transport = observer.sdk.ResponseUnknownError("lost reply")
        transport.__cause__ = EOFError()
        for error, reason in ((observer.sdk.ServerError("limit"), "server"),
                              (observer.sdk.ResponseUnknownError("invalid"), "invalid_reply"),
                              (transport, "transport")):
            log = self.root / reason
            self.session.kv_compare_put.side_effect = [None, error]
            history = observer.record(self.session, run, log)
            self.assertEqual((history.acks, history.stop, history.reason), (1, "unknown", reason))
            report = dict(project=run.project, profile=run.profile, run_id=run.run_id,
                          acknowledged=history.acks, record_reason=history.reason)
            if reason != "transport":
                with self.assertRaisesRegex(RuntimeError, "expected transport"):
                    process.check_terminal(log, report)
                continue
            self.assertEqual(len(process.check_terminal(log, report)), 64)
            data = log.read_bytes()
            client = Mock()
            client.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, "already stopped"):
                process.check_active(client, log)
            for cut in range(1, len(run.event("unknown", 1)) + 1):
                log.write_bytes(data[:-cut])
                with self.assertRaisesRegex(RuntimeError, "incomplete terminal"):
                    process.check_terminal(log, report)
            process.check_active(client, log)
            client.poll.return_value = 1
            with self.assertRaisesRegex(RuntimeError, "already stopped"):
                process.check_active(client, log)

    def test_control_pipe_deadline_includes_partial_lines(self):
        reader, writer = os.pipe()
        with os.fdopen(reader, "r") as source, os.fdopen(writer, "wb") as sink:
            sink.write(b"no newline")
            sink.flush()
            with self.assertRaises(TimeoutError):
                process.control_line(source, 100, 0.05)
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            process.control_line(io.StringIO("truncated"), 100, 1)

    def test_truncated_records(self):
        data = self.run.header()
        for index in range(6):
            for kind in ("intent", "ack"):
                line = self.run.event(kind, index)
                for n in range(len(line)):
                    history = observer.read_history(io.BytesIO(data + line[:n]))
                    self.assertEqual(history.acks, index)
                    self.assertEqual(history.truncated, n > 0)
                    self.assertEqual(history.stop, "unknown" if kind == "ack" else "stopped")
                data += line
        for bad in (data[:20], data + b"x", data.replace(b"ack 2", b"ack 3"),
                    self.run.header() + self.run.event("intent", 2), data[:-8] + b"X"):
            with self.assertRaises(observer.ObserverError):
                observer.read_history(io.BytesIO(bad))

    def test_atomic_outcome_requires_both_changes_or_neither(self):
        run = observer.Run(self.run.project, "ordinary", self.run.run_id, 1, atomic=True)
        self.session.kv_compare_put.side_effect = lambda k, _, v: self.values.update({k: v})
        self.session.kv_put_many.side_effect = ConnectionResetError()
        history = observer.record(self.session, run, self.path)
        self.assertEqual(history, observer.History(run, 1, "unknown"))
        self.assertEqual(history, self.read())
        (keep, old, new), (remove, _, inserted) = run.changes(1)
        self.session.kv_put_many.assert_called_once_with([(keep, new), (remove, inserted)])
        self.session.kv_compare_delete.assert_not_called()
        self.assertEqual(observer.verify(self.session, history)["ambiguous_state"], "before")
        self.values[keep] = new
        with self.assertRaisesRegex(observer.ObserverError, "partial atomic write"):
            observer.verify(self.session, history)
        self.values[remove] = inserted
        self.assertEqual(observer.verify(self.session, history)["ambiguous_state"], "after")
        self.values[keep] = old
        with self.assertRaisesRegex(observer.ObserverError, "partial atomic write"):
            observer.verify(self.session, history)
        raw = self.path.read_bytes()
        for tag in (b"v1", b"v3"):
            with self.assertRaises(observer.ObserverError):
                observer.read_history(io.BytesIO(raw.replace(b"v2 ", tag + b" ", 1)))
        # Even a checksum-valid v1 header cannot reinterpret v2 records.
        with self.assertRaises(observer.ObserverError):
            legacy = observer.Run(run.project, run.profile, run.run_id, run.groups)
            observer.read_history(io.BytesIO(legacy.header() + raw[len(run.header()):]))

    def test_atomic_refusal_and_ack_bind_the_overwritten_value(self):
        run = observer.Run(self.run.project, "ordinary", self.run.run_id, 1, atomic=True)
        (keep, old, new), (remove, _, inserted) = run.changes(1)
        self.values[keep] = old
        refusal = observer.History(run, 1, "refused")
        observer.verify(self.session, refusal)
        self.values[keep] = new
        with self.assertRaises(observer.ObserverError):
            observer.verify(self.session, refusal)
        complete = observer.History(run, 3, "complete")
        observer.verify(self.session, complete)
        self.values[remove] = inserted
        with self.assertRaises(observer.ObserverError):
            observer.verify(self.session, complete)
        del self.values[remove]
        self.values[keep] = old
        with self.assertRaises(observer.ObserverError):
            observer.verify(self.session, complete)

    def test_unknown_delete_allows_only_the_two_whole_states(self):
        self.session.kv_compare_delete.side_effect = observer.sdk.ResponseUnknownError("private")
        self.session.kv_compare_put.side_effect = lambda key, _, value: self.values.update({key: value})
        result = observer.record(self.session, self.run, self.path)
        self.assertEqual(result, observer.History(self.run, 2, "unknown"))
        self.assertEqual(self.read(), result)
        self.session.kv_compare_delete.assert_called_once()
        self.assertEqual(self.session.kv_compare_put.call_count, 2)
        self.assertNotIn(b"private", self.path.read_bytes())
        key = self.run.operation(2)[0]
        self.assertEqual(observer.verify(self.session, result)["ambiguous_state"], "before")
        del self.values[key]
        self.assertEqual(observer.verify(self.session, result)["ambiguous_state"], "after")
        self.values[key] = b"torn"
        with self.assertRaises(observer.ObserverError):
            observer.verify(self.session, result)

    def test_refusal_and_unstarted_keys_must_be_absent(self):
        self.session.kv_compare_put.side_effect = observer.sdk.ServerError("busy")
        result = observer.record(self.session, self.run, self.path)
        self.assertEqual(self.read(), observer.History(self.run, 0, "refused"))
        self.session.kv_compare_put.assert_called_once()
        for index in (0, 4):
            key, _, value = self.run.operation(index)
            self.values[key] = value
            with self.assertRaises(observer.ObserverError):
                observer.verify(self.session, result)
            self.values.clear()
        self.values["foreign"] = b"x"
        with self.assertRaisesRegex(observer.ObserverError, "listing"):
            observer.verify(self.session, result)

    def test_no_existing_data_or_oracle_reuse(self):
        self.values["foreign"] = b"x"
        with self.assertRaises(observer.ObserverError):
            observer.record(self.session, self.run, self.path)
        self.assertFalse(self.path.exists())
        self.values.clear()
        self.path.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            observer.record(self.session, self.run, self.path)
        self.assertEqual(self.path.read_bytes(), b"existing")
        self.session.kv_compare_put.assert_not_called()
        with self.assertRaises(observer.ObserverError):
            observer.Run("production", "ordinary", "0" * 32, 2)
        with self.assertRaises(observer.ObserverError):
            observer.check_profile(self.session, "economy")

    def test_oracle_lock_and_sync_failure(self):
        with observer.oracle(self.path, create=True):
            with self.assertRaises(BlockingIOError):
                self.read()
        with patch.object(observer.os, "fsync", side_effect=[None, None, OSError()]):
            with self.assertRaises(OSError):
                observer.record(self.session, self.run, self.root / "other")
        self.session.kv_compare_put.assert_not_called()

    def test_failed_ack_write_stops_before_next_dispatch(self):
        real_append = observer.append

        def fail_ack(journal, line):
            if line.startswith(b"ack "):
                journal.write(line[:8])
                raise OSError("interrupted local write")
            real_append(journal, line)

        with patch.object(observer, "append", side_effect=fail_ack), self.assertRaises(OSError):
            observer.record(self.session, self.run, self.path)
        self.session.kv_compare_put.assert_called_once()
        result = self.read()
        self.assertEqual(result, observer.History(self.run, 0, "unknown", True))
        self.assertEqual(observer.verify(self.session, result)["ambiguous_state"], "before")
        key, _, value = self.run.operation(0)
        self.values[key] = value
        self.assertEqual(observer.verify(self.session, result)["ambiguous_state"], "after")

    def test_paged_listing_matches_point_reads(self):
        run = observer.Run(self.run.project, self.run.profile, self.run.run_id, 130)
        for index in range(0, 390, 3):
            key, _, value = run.operation(index)
            self.values[key] = value
        keys = sorted(self.values)
        self.session.kv_keys.side_effect = [
            {"keys": keys[:128], "next_after": keys[127]},
            {"keys": keys[128:], "next_after": None},
        ]
        report = observer.verify(self.session, observer.History(run, 390, "complete"))
        self.assertEqual(report["present"], 130)
        self.session.kv_keys.assert_called_with(after=keys[127], limit=128)

    def test_cli_guard(self):
        flags = ["record", "--project", self.run.project, "--profile", "ordinary", "--host",
                 "127.0.0.1", "--port", "7443", "--server-name", "localhost", "--credential",
                 "operator", "--ca-file", "cert", "--oracle", str(self.path)]
        for extra in (["--groups", "1"], ["--disposable-target", "--groups", "0"],
                      ["--disposable-target", "--groups", "2049"],
                      ["--disposable-target", "--groups", "1", "--journal-sha256", "0" * 64]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                observer.parse_args(flags + extra)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            observer.parse_args(["verify", *flags[1:], "--disposable-target", "--atomic"])
        for digest in ("", "0" * 63, "0" * 65, "g" * 64):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                observer.parse_args(["verify", *flags[1:], "--disposable-target", "--journal-sha256", digest])

    @unittest.skipUnless(os.environ.get("EMDA_SERVER") and sys.version_info >= (3, 15),
                         "set EMDA_SERVER and use Python 3.15 for private TLS")
    def test_tls_restart(self):
        self.restart(atomic=False)

    @unittest.skipUnless(os.environ.get("EMDA_SERVER") and sys.version_info >= (3, 15),
                         "set EMDA_SERVER and use Python 3.15 for private TLS")
    def test_tls_atomic_restart(self):
        self.restart(atomic=True)

    def restart(self, *, atomic):
        cert, key = drill.generate_self_signed_tls(self.root / "tls", [])
        tokens = {profile: secrets.token_hex(32) for profile in observer.PROFILES}
        projects = [drill.build_project_spec("durability-test-" + profile, token,
                    economy_bytes=16 << 20 if profile == "economy" else None)
                    for profile, token in tokens.items()]
        config = drill.write_server_config(self.root / "config",
            data_root=drill.make_private_dir(self.root / "data"), tls_cert=cert, tls_key=key,
            projects=projects)
        runs = {}
        digests = {}
        inodes = {}
        for action in ("record", "verify"):
            with ExitStack() as stack:
                binary = Path(os.environ["EMDA_SERVER"])
                if action == "record":
                    writer = stack.enter_context(subprocess.Popen(
                        [binary, config], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, text=True, umask=0o077))
                    stack.callback(lambda: writer.kill() if writer.poll() is None else None)
                    port = drill.wait_ready_port(writer)
                else:
                    writer, port = drill.start_server(stack, binary, config, action, [])
                for profile, token in tokens.items():
                    path = self.root / (profile + ".log")
                    flags = [action, "--project", "durability-test-" + profile, "--profile", profile,
                             "--disposable-target", "--host", "127.0.0.1", "--port", str(port),
                             "--server-name", "localhost", "--credential", "operator",
                             "--ca-file", str(cert), "--oracle", str(path)]
                    if atomic and action == "record":
                        flags.append("--atomic")
                    if action == "verify":
                        flags.extend(["--journal-sha256", digests[profile]])
                    output = io.StringIO()
                    with patch.dict(os.environ, EMDA_OBSERVER_TOKEN=token), redirect_stdout(output):
                        self.assertEqual(observer.main(flags + (["--groups", "4"] if action == "record" else [])), 0)
                    report = json.loads(output.getvalue())
                    if sys.platform == "linux":
                        directory = self.root / "data" / ("durability-test-" + profile) / "data"
                        with self.assertRaises(ValueError):
                            host.open_log_inode(Path("/proc/self"), directory)
                        inode = host.open_log_inode(Path("/proc") / str(writer.pid), directory)
                        self.assertEqual(inodes.setdefault(profile, inode), inode)
                    self.assertNotIn(token, output.getvalue() + path.read_text())
                    self.assertEqual(report["acknowledged"], 12)
                    if atomic:
                        self.assertEqual(report["atomic_batches_acknowledged"], 4)
                    else:
                        self.assertNotIn("atomic_batches_acknowledged", report)
                    self.assertEqual(report["journal_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
                    if action == "record":
                        digests[profile] = report["journal_sha256"]
                        runs[profile] = report["run_id"]
                    else:
                        self.assertEqual(report["run_id"], runs[profile])
                        self.assertIs(report["journal_digest_pinned"], True)
                        self.assertEqual((report["present"], report["absent"]), (4, 4))
                if action == "record":
                    # No graceful shutdown may flush the candidate's ACKs.
                    writer.kill()
                    self.assertEqual(writer.wait(timeout=10), -signal.SIGKILL)
        self.assertNotEqual(runs["ordinary"], runs["economy"])
