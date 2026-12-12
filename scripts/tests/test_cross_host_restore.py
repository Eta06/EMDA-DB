from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cross_host_restore as restore


MANIFEST_ERROR = b"project archive manifest authentication failed"
BACKUP_ERROR = b"encrypted backup authentication or cryptography failed"


class ArchiveRejectionTest(unittest.TestCase):
    @mock.patch.object(restore.subprocess, "run")
    def test_missing_input_exit_one_is_not_authentication_rejection(self, run):
        run.return_value = subprocess.CompletedProcess(
            [], 1, stdout=b"", stderr=b"emda-server: No such file or directory (os error 2)")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "archive rejection lacked"):
                restore.reject(Path("/emda-server"), Path(tmp) / "destination",
                               BACKUP_ERROR.decode(), "encrypted-restore")

    @mock.patch.object(restore.subprocess, "run")
    def test_authentication_rejection_must_not_publish_destination(self, run):
        run.return_value = subprocess.CompletedProcess(
            [], 1, stdout=b"", stderr=b"Error: " + BACKUP_ERROR + b"\n")
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "destination"
            destination.mkdir()
            with self.assertRaisesRegex(RuntimeError, "published a destination"):
                restore.reject(Path("/emda-server"), destination, BACKUP_ERROR.decode(),
                               "encrypted-restore")


class VerifyChecksTest(unittest.TestCase):
    def test_members_are_corrupted_separately_and_refusals_are_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "scratch"
            root.mkdir()
            binary = Path(tmp) / "emda-server"
            binary.write_bytes(b"test server")
            archive = Path(tmp) / "archive"
            ordinary = archive / "ordinary"
            ordinary.mkdir(parents=True)
            members = {
                "manifest": bytes(range(120)),
                "data.emda": b"ordinary data" * 8,
                "sql.emda": b"ordinary sql" * 8,
            }
            for name, contents in members.items():
                (ordinary / name).write_bytes(contents)
            economy = archive / "economy.emda"
            economy.write_bytes(b"economy data" * 8)
            key = Path(tmp) / "archive.key"
            key.write_bytes(b"k" * 32)
            opts = SimpleNamespace(phase="verify", binary=binary, archive=archive, key=key,
                                   new_witness=None)
            negative_calls = []

            def run(args, **kwargs):
                command = args[1]
                if command in ("encrypted-project-restore", "encrypted-restore"):
                    source = Path(args[2])
                    archive_key = Path(args[4])
                    original = ordinary if command == "encrypted-project-restore" else economy
                    if source != original or archive_key != key:
                        negative_calls.append((command, source.name, archive_key != key))
                        if command == "encrypted-project-restore" and source.parent == root \
                                and source.name.startswith("bad-"):
                            name = source.name.removeprefix("bad-")
                            changed = [member for member in members
                                       if (source / member).read_bytes() != members[member]]
                            self.assertEqual(changed, [name])
                        error = MANIFEST_ERROR if command == "encrypted-project-restore" and (
                            source.name == "bad-manifest" or archive_key != key) else BACKUP_ERROR
                        return subprocess.CompletedProcess(
                            args, 1, stdout=b"", stderr=b"Error: " + error + b"\n")
                return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")

            with mock.patch.object(restore.subprocess, "run", side_effect=run), \
                    mock.patch.object(restore, "projects"), \
                    mock.patch.object(restore.drill, "generate_self_signed_tls"):
                report = restore.execute(opts, root)

            expected = [
                ("encrypted-project-restore", "bad-manifest", False),
                ("encrypted-project-restore", "bad-data.emda", False),
                ("encrypted-project-restore", "bad-sql.emda", False),
                ("encrypted-restore", "bad-economy.emda", False),
                ("encrypted-project-restore", "ordinary", True),
                ("encrypted-restore", "economy.emda", True),
            ]
            self.assertEqual(negative_calls, expected)
            self.assertEqual(report["refused"], len(negative_calls))
            self.assertEqual(report["refused"], 6)
            for name, contents in members.items():
                self.assertEqual((ordinary / name).read_bytes(), contents)
            self.assertEqual(economy.read_bytes(), b"economy data" * 8)


if __name__ == "__main__":
    unittest.main()
