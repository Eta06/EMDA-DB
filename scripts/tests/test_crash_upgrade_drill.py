"""Offline regression checks and an optional real two-binary loopback drill."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crash_upgrade_drill as crash


class CrashUpgradeTest(unittest.TestCase):
    def test_only_whole_last_values_allowed(self):
        session = Mock()
        session.document_get.side_effect = lambda _, key: {"label": "kept"} if key == "1" else None
        session.sql_read.return_value = {"rows": [[1, "kept"]]}
        values = {"keep": crash.BEFORE}
        session.kv_get.side_effect = values.get
        for value, expected in [(crash.BEFORE, "before"), (crash.AFTER, "after")]:
            values["last"] = value
            self.assertEqual(crash.verify(session), expected)
        for bad in [None, b"", crash.AFTER[:-1], crash.BEFORE + crash.AFTER]:
            values["last"] = bad
            with self.assertRaisesRegex(RuntimeError, "torn"):
                crash.verify(session)
        values.update(last=crash.AFTER, gone=b"resurrected")
        with self.assertRaisesRegex(RuntimeError, "acknowledged"):
            crash.verify(session)

    def test_candidate_requires_whole_sql_and_acknowledged_controls(self):
        session = Mock()
        session.kv_get.return_value = b"committed"
        session.document_get.return_value = {"label": "new"}
        for rev in (1, 2):
            session.sql_read.return_value = {"rows": [[1, rev], [2, rev], [3, 7]]}
            self.assertEqual(crash.candidate_state(session), rev)
        for rows in ([], [[1, 1], [2, 2], [3, 7]], [[1, 2], [2, 1], [3, 7]],
                     [[1, 1], [2, 1]], [[1, 0], [2, 0], [3, 7]],
                     [[1, True], [2, 1], [3, 7]], [[1, 2], [2, 2], [3, 8]]):
            session.sql_read.return_value = {"rows": rows}
            with self.assertRaisesRegex(RuntimeError, "SQL state"):
                crash.candidate_state(session)
        session.sql_read.return_value = {"rows": [[1, 1], [2, 1], [3, 7]]}
        with self.assertRaisesRegex(RuntimeError, "SQL state"):
            crash.candidate_state(session, (3,))
        session.document_get.return_value = None
        with self.assertRaisesRegex(RuntimeError, "document acknowledgement"):
            crash.candidate_state(session)
        session.kv_get.return_value = b""
        with self.assertRaisesRegex(RuntimeError, "KV acknowledgement"):
            crash.candidate_state(session)

    def test_clone_has_original_absolute_path_and_independent_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            active = Path(tmp).resolve() / "active"
            active.mkdir(mode=0o700)
            checkpoint = active / "checkpoint"
            checkpoint.write_bytes(b"old")
            (active / "selection").write_text(str(checkpoint))
            original, baseline = crash.preserve(active)
            selected = Path((active / "selection").read_text())
            self.assertEqual(selected, checkpoint)
            selected.write_bytes(b"new")
            self.assertEqual(crash.manifest(original), baseline)
            self.assertNotEqual(crash.manifest(active), baseline)

    def test_linux_witness_required_and_compared(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(crash.sys, "platform", "linux"):
            active = Path(tmp) / "active"
            active.mkdir(mode=0o700)
            (active / "records.log").write_bytes(b"EMDALOG3")
            with patch.object(os, "listxattr", return_value=[], create=True):
                with self.assertRaisesRegex(RuntimeError, "missing V3"):
                    crash.manifest(active)

            def attributes(path):
                return ["user.db.commit.v3"] if Path(path).is_file() else []

            def witness(path, name):
                return b"original" if Path(path).parent.name == "preserved" else b"altered"

            # Simulate copy2 silently losing a witness without relying on the
            # test host's filesystem support for Linux extended attributes.
            with patch.object(os, "listxattr", side_effect=attributes, create=True), \
                    patch.object(os, "getxattr", side_effect=witness, create=True), \
                    patch.object(crash.shutil, "copystat"):
                with self.assertRaisesRegex(RuntimeError, "differs"):
                    crash.preserve(active)

    def test_failure_cleans_private_scratch(self):
        with tempfile.TemporaryDirectory() as tmp:
            binaries = [Path(tmp) / label for label in ("old", "new")]
            for binary in binaries:
                binary.write_text(binary.name)
            scratch = []

            def fail(folder, recorder):
                scratch.append(folder.parent)
                self.assertEqual(folder.parent.stat().st_mode & 0o777, 0o700)
                (folder.parent / "key").write_text("disposable")
                raise RuntimeError("injected failure")

            with patch.object(crash.drill, "generate_self_signed_tls", side_effect=fail):
                with self.assertRaisesRegex(RuntimeError, "injected failure"):
                    crash.run(*binaries)
            self.assertFalse(scratch[0].exists())
            self.assertTrue(all(binary.exists() for binary in binaries))

    @unittest.skipUnless(os.environ.get("EMDA_RELEASED_SERVER") and os.environ.get("EMDA_SERVER")
                         and sys.version_info >= (3, 15), "set EMDA_RELEASED_SERVER and EMDA_SERVER on Python 3.15")
    def test_real_upgrade(self):
        report = crash.run(Path(os.environ["EMDA_RELEASED_SERVER"]), Path(os.environ["EMDA_SERVER"]))
        ordinary, economy = report["results"]
        for result in (ordinary, economy):
            self.assertEqual(result["signal"], "SIGKILL")
            self.assertGreater(result["last_frame_bytes_sent"], len(crash.AFTER) * 2)
            self.assertTrue(result["preserved_unchanged"])
            self.assertEqual(len(set(result["last_value"].values())), 1)
            self.assertEqual(result["candidate_signal"], "SIGKILL")
            self.assertGreater(result["candidate_last_frame_bytes_sent"], len(crash.UPDATE))
            revisions = result["candidate_sql_revision"]
            self.assertEqual(set(revisions), {"candidate_recovery", "candidate_restart"})
            self.assertIn(revisions["candidate_recovery"], (1, 2))
            self.assertEqual(len(set(revisions.values())), 1)
            self.assertEqual(result["visible_signal"], "SIGKILL")
            self.assertGreater(result["visible_frame_bytes_sent"], len(crash.UPDATE))
            self.assertEqual(result["observed_revision"], 3)
            self.assertEqual(result["recovered_revision"], 3)
        phases = {"recovery", "restart", "candidate_recovery", "candidate_restart", "visible_recovery"}
        self.assertEqual(set(ordinary["last_value"]), phases)
        self.assertEqual(set(economy["last_value"]),
                         phases | {"after_reclaim", "restart_after_reclaim"})
