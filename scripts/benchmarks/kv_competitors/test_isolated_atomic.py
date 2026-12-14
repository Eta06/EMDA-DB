import tempfile
import unittest
from pathlib import Path

from . import isolated_atomic as lab


class IsolatedAtomicTests(unittest.TestCase):
    def test_each_key_has_one_writer_and_final_revision(self):
        pool = [bytes([i]) * 4088 for i in range(lab.POOL)]
        for mode in ("insert", "overwrite"):
            latest = {}
            for n in range(lab.CALLS * lab.LANES):
                chunk = lab.batch(n, mode, pool)
                self.assertEqual(len(chunk), lab.WIDTH)
                for k, v in chunk:
                    self.assertEqual(len(v), 4096)
                    i = int(k[1:])
                    revision = int.from_bytes(v[:8], "big")
                    self.assertEqual(i // lab.WIDTH % lab.LANES, n % lab.LANES)
                    self.assertGreater(revision, latest.get(i, -1))
                    latest[i] = revision
            size = 51200 if mode == "insert" else 256
            self.assertEqual(latest, {k: 51200 - size + k for k in range(size)})

    def test_memory_refuses_swap_wrong_limit_and_oom(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            files = {"memory.max": str(64 << 20), "memory.swap.max": "0",
                     "memory.current": "10", "memory.peak": "20",
                     "memory.stat": "anon 5\nfile 3\n",
                     "memory.events": "max 100\noom 0\noom_kill 0\n"}
            for name, data in files.items():
                (path / name).write_text(data)
            self.assertEqual(lab.memory(path, 64)["peak"], 20)
            for name, bad in (("memory.max", "1024"), ("memory.swap.max", "1"),
                              ("memory.events", "oom 1\noom_kill 0"),
                              ("memory.events", "oom 0\noom_kill 1")):
                (path / name).write_text(bad)
                with self.assertRaises(RuntimeError):
                    lab.memory(path, 64)
                (path / name).write_text(files[name])
