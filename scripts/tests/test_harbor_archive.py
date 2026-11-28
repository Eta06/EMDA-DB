import hashlib
import io
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "harbor"))
from archive_receiver import LifecycleError, check_volume, receive


class ArchiveReceiverTest(unittest.TestCase):
    def test_partial_wrong_and_duplicate_upload_do_not_replace_an_archive(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            content = b"EMDAENC1" + b"archive data fixture"
            digest = hashlib.sha256(content).hexdigest()
            name = "test-log"
            for data, checksum in [(content[:-1], digest), (content + b"x", digest),
                                   (content, "0" * 64), (b"plaintext" + content[9:], digest)]:
                with self.assertRaises(LifecycleError):
                    receive(root, name, len(content), checksum, io.BytesIO(data))
                self.assertFalse((root / (name + ".emda")).exists())
                self.assertFalse((root / ".incoming").exists())
            receive(root, name, len(content), digest, io.BytesIO(content))
            receive(root, name, len(content), digest, io.BytesIO(content))
            with self.assertRaises(LifecycleError):
                receive(root, name, len(content), "0" * 64, io.BytesIO(content))
            self.assertEqual((root / (name + ".emda")).read_bytes(), content)
            with self.assertRaises(LifecycleError):
                check_volume(root, 1 << 30)
