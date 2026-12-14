"""Exercise actual observer output with a simulated transport interruption."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import power_cut_evidence as evidence
import durability_observer as observer

BINARY = "a" * 64


def save(path, data):
    path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
    path.chmod(0o600)


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root / "ordinary"
        for profile in observer.PROFILES:
            self.generate(profile, 2, profile == "ordinary")

    def generate(self, profile, acks, applied, *, atomic=False):
        directory = self.root / profile
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / "oracle.log"
        path.unlink(missing_ok=True)
        session = Mock()
        usage = dict(data={}, sql={})
        if profile == "economy":
            usage["economy_data"] = {}
        session.project_usage.return_value = usage
        values = {}
        session.kv_keys.side_effect = lambda **kw: dict(keys=sorted(values), next_after=None)
        session.kv_get.side_effect = values.get
        sent = 0

        def write(key, before, after=None):
            nonlocal sent
            self.assertEqual(values.get(key), before)
            if sent != acks or applied:
                if after is None:
                    del values[key]
                else:
                    values[key] = after
            sent += 1
            if sent == acks + 1:
                raise ConnectionResetError()

        def batch(entries):
            nonlocal sent
            if sent != acks or applied:
                values.update(entries)
            sent += 1
            if sent == acks + 1:
                raise ConnectionResetError()

        session.kv_put_many.side_effect = batch
        session.kv_compare_put.side_effect = session.kv_compare_delete.side_effect = write
        for phase, action in (("before", "record"), ("after", "verify")):
            capture = directory / (phase + ".json")
            save(capture, dict(boot_id=str(uuid.uuid4()), binary_sha256=BINARY,
                               log_access="writable", log_inode="123" if profile == "ordinary" else "456",
                               machine="Raspberry Pi 5 Model B Rev 1.1", kernel="6.12.34+rpt-rpi-2712",
                               device="/dev/nvme0n1p2", model="Test NVMe", firmware="F1",
                               write_cache="write back", filesystem="ext4", mount_options="rw,noatime"))
            args = [action, "--host", "127.0.0.1", "--port", "1234", "--server-name", "localhost",
                    "--project", "durability-test-" + profile, "--profile", profile, "--disposable-target",
                    "--credential", "observer", "--ca-file", "unused", "--oracle", str(path),
                    "--host-capture", str(capture), "--binary-sha256", BINARY]
            if action == "record":
                args.extend(["--groups", "2"])
                if atomic:
                    args.append("--atomic")
            else:
                args.extend(["--journal-sha256", result["journal_sha256"]])
            out = io.StringIO()
            with patch.dict(os.environ, EMDA_OBSERVER_TOKEN="0" * 64), patch.object(observer.sdk, "Client") as client:
                client.return_value.open_session.return_value.__enter__.return_value = session
                with redirect_stdout(out):
                    code = observer.main(args)
            self.assertEqual(code, int(acks == 0 or (action == "record" and acks < 6)))
            result = json.loads(out.getvalue())
            save(directory / (action + ".json"), result)

    def reject(self, binary=BINARY):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(evidence.main([str(self.root), "--binary-sha256", binary]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn(str(self.root), err.getvalue())

    def test_candidate_refuses_two_matching_legacy_trials(self):
        self.assertIn("profiles", evidence.verify(self.root, BINARY))
        args = [str(self.root), "--binary-sha256", BINARY, "--require-atomic"]
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.assertEqual(evidence.main(args), 1)
        self.assertEqual(out.getvalue(), "")
        self.generate("ordinary", 4, True, atomic=True)
        self.generate("economy", 5, False, atomic=True)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(evidence.main(args), 0)
        self.assertIn("profiles", json.loads(out.getvalue()))

    def test_candidate_requires_atomic_before_preflight_receipt(self):
        for path in (self.root / "economy").iterdir():
            if path.name != "before.json":
                path.unlink()
        args = [str(self.root), "--binary-sha256", BINARY, "--preflight-economy"]
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.assertEqual(evidence.main(args + ["--require-atomic"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.generate("ordinary", 4, True, atomic=True)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(evidence.main(args + ["--require-atomic"]), 0)
        self.assertEqual(json.loads(out.getvalue())["ordinary"]["atomic_batches_acknowledged"], 1)

    def test_atomic_requires_a_batch_ack(self):
        self.generate("ordinary", 1, True, atomic=True)
        self.generate("economy", 5, False, atomic=True)
        self.reject()

    def test_atomic_evidence_binds_workload_and_count(self):
        self.generate("ordinary", 4, True, atomic=True)
        self.reject()  # Second profile still uses v1.
        self.generate("economy", 5, False, atomic=True)
        pair = evidence.verify(self.root, BINARY)["profiles"]
        self.assertEqual(pair["ordinary"]["atomic_batches_acknowledged"], 1)
        self.assertEqual(pair["economy"]["atomic_batches_acknowledged"], 2)
        for action in ("record", "verify"):
            path = self.directory / (action + ".json")
            report = json.loads(path.read_text())
            save(path, dict(report, atomic_batches_acknowledged=2))
            self.reject()
            save(path, report)

    def test_each_interrupted_operation(self):
        for acks in range(1, 6):
            for applied in (False, True):
                self.generate("ordinary", acks, applied)
                result = evidence.verify(self.root, BINARY)
                self.assertEqual(result["status"], "consistent_requires_manual_review")
                self.assertEqual(result["profiles"]["ordinary"]["acknowledged"], acks)
                self.assertEqual(result["profiles"]["ordinary"]["ambiguous_state"], "after" if applied else "before")

    def test_preflight_stops_before_credentials_or_writes(self):
        capture = self.directory / "before.json"
        original = capture.read_bytes()
        old = json.loads(original)
        del old["log_access"]
        path = self.directory / "unused.log"
        flags = ["record", "--host", "127.0.0.1", "--port", "1234", "--server-name", "localhost",
                 "--project", "durability-test-ordinary", "--profile", "ordinary", "--disposable-target",
                 "--credential", "observer", "--ca-file", "unused", "--oracle", str(path),
                 "--groups", "2", "--host-capture", str(capture)]
        with patch.object(observer.sdk, "Client") as client, patch.object(observer.getpass, "getpass") as prompt:
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                observer.main(flags)
            verify = ["verify", *flags[1:flags.index("--groups")], "--host-capture", str(capture),
                      "--binary-sha256", BINARY]
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                observer.main(verify)
            for raw in [original, json.dumps(old).encode(), b'{"log_inode":"999",' + original[1:], b"[]", b"NOT-A-CAPTURE",
                        b"[" * 3000 + b"]" * 3000]:
                save(capture, raw)
                expected = "b" * 64 if raw == original else BINARY
                with self.assertRaises(observer.ObserverError):
                    observer.main(flags + ["--binary-sha256", expected])
            client.assert_not_called()
            prompt.assert_not_called()
            self.assertFalse(path.exists())

    def test_no_interruption_or_no_ack(self):
        for acks in (0, 6):
            self.generate("ordinary", acks, False)
            self.reject()

    def test_observer_mismatch(self):
        self.reject("b" * 64)
        for name, fields in [
            ("record", dict(record_reason="server", planned=7, acknowledged=2.0, truncated_tail=0,
                            run_id="a", profile="economy", host_capture_sha256="b" * 64)),
            ("verify", dict(present=True, absent=4, journal_digest_pinned=False, ambiguous_state="invalid",
                            journal_sha256="b" * 64, project="durability-test-economy")),
        ]:
            path = self.directory / (name + ".json")
            original = json.loads(path.read_bytes())
            for key, value in fields.items():
                with self.subTest(key=key):
                    save(path, {**original, key: value})
                    self.reject()
            save(path, original)

    def set_economy_boot(self, phase, boot):
        directory = self.root / "economy"
        capture = directory / (phase + ".json")
        save(capture, dict(json.loads(capture.read_bytes()), boot_id=boot))
        report = directory / ("record.json" if phase == "before" else "verify.json")
        save(report, dict(json.loads(report.read_bytes()),
                          host_capture_sha256=evidence.digest(capture.read_bytes())))

    def test_one_reboot_cannot_count_as_two_sequential_trials(self):
        for phase in ("before", "after"):
            boot = json.loads((self.directory / (phase + ".json")).read_bytes())["boot_id"]
            self.set_economy_boot(phase, boot)
        self.reject()

    def test_sequential_boot_boundaries(self):
        first = json.loads((self.directory / "before.json").read_bytes())["boot_id"]
        recovered = json.loads((self.directory / "after.json").read_bytes())["boot_id"]
        self.set_economy_boot("before", first)
        self.reject()
        self.set_economy_boot("before", recovered)
        self.assertEqual(evidence.verify(self.root, BINARY)["status"], "consistent_requires_manual_review")
        self.set_economy_boot("after", first)
        self.reject()
        self.set_economy_boot("before", str(uuid.uuid4()))
        self.set_economy_boot("after", recovered)
        self.reject()

    def test_pinned_preflight_detects_replacement_of_otherwise_valid_evidence(self):
        path = self.root / "economy-preflight.json"
        directory = self.root / "economy"
        retained = {f: f.read_bytes() for f in directory.iterdir() if f.name != "before.json"}
        for f in retained:
            f.unlink()
        save(path, evidence.verify(self.root, BINARY, preflight_economy=True))
        pin = evidence.digest(path.read_bytes())
        for f, raw in retained.items():
            save(f, raw)
        result = evidence.verify(self.root, BINARY, preflight_sha256=pin)
        self.assertEqual(result["preflight_sha256"], pin)
        with self.assertRaisesRegex(ValueError, "unexpected preflight digest"):
            evidence.verify(self.root, BINARY, preflight_sha256="0" * 64)
        self.set_economy_boot("before", str(uuid.uuid4()))
        evidence.verify(self.root, BINARY)
        with self.assertRaisesRegex(ValueError, "evidence changed"):
            evidence.verify(self.root, BINARY, preflight_sha256=pin)

    def test_second_trial_preflight(self):
        def preflight(ok):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = evidence.main([str(self.root), "--binary-sha256", BINARY, "--preflight-economy"])
            self.assertEqual(code, 0 if ok else 1)
            if ok:
                return json.loads(out.getvalue())
            self.assertEqual(out.getvalue(), "")
            self.assertNotIn(str(self.root), err.getvalue())

        preflight(False)  # existing trial
        directory = self.root / "economy"
        path = directory / "before.json"
        for file in directory.iterdir():
            if file != path:
                file.unlink()
        original = json.loads(path.read_bytes())
        ordinary = json.loads((self.directory / "before.json").read_bytes())
        recovered = json.loads((self.directory / "after.json").read_bytes())
        for key, value in (("boot_id", ordinary["boot_id"]), ("log_inode", ordinary["log_inode"]),
                           ("binary_sha256", "f" * 64), ("firmware", "other")):
            save(path, dict(original, **{key: value}))
            preflight(False)
        save(path, dict(original, boot_id=recovered["boot_id"]))
        path.chmod(0o644)
        preflight(False)
        path.chmod(0o600)
        result = preflight(True)
        self.assertEqual(result["status"], "economy_preflight_only")
        self.assertEqual(result["economy_before_sha256"], evidence.digest(path.read_bytes()))
        self.assertEqual(result["ordinary"]["acknowledged"], 2)
        self.reject()  # preflight is never sufficient for the paired check
        (self.directory / "verify.json").unlink()
        preflight(False)

    def test_reused_log_rejected_even_with_matching_capture_hashes(self):
        for phase, action in (("before", "record"), ("after", "verify")):
            path = self.directory / (phase + ".json")
            save(path, dict(json.loads(path.read_bytes()), log_inode="456"))
            report = self.directory / (action + ".json")
            save(report, dict(json.loads(report.read_bytes()), host_capture_sha256=evidence.digest(path.read_bytes())))
        self.reject()

    def test_rehashed_capture_changes(self):
        path = self.directory / "after.json"
        before = json.loads((self.directory / "before.json").read_bytes())
        original = json.loads(path.read_bytes())
        verify = self.directory / "verify.json"
        for key, value in dict(boot_id=before["boot_id"], device="/dev/nvme0n1p3", log_inode="789",
                               binary_sha256="f" * 64, write_cache="write through", firmware="F2").items():
            save(path, {**original, key: value})
            save(verify, dict(json.loads(verify.read_bytes()), host_capture_sha256=evidence.digest(path.read_bytes())))
            self.reject()

    def test_missing_explicit_transport_event_even_if_rehashed(self):
        path = self.directory / "oracle.log"
        lines = path.read_bytes().splitlines(keepends=True)
        for last in (b"", lines[-1][:-1], lines[-1] + b"extra"):
            save(path, b"".join(lines[:-1]) + last)
            for action in ("record.json", "verify.json"):
                report = self.directory / action
                save(report, dict(json.loads(report.read_bytes()), journal_sha256=evidence.digest(path.read_bytes())))
            self.reject()

    def test_unsafe_or_malformed_evidence(self):
        path = self.directory / "record.json"
        original = path.read_bytes()
        path.chmod(0o644)
        self.reject()
        for data in (b'{"action":"record",' + original[1:], b" " * 16384 + original, b"\xff", b"[]"):
            save(path, data)
            self.reject()
        path.unlink()
        self.reject()
