import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "harbor"
sys.path.insert(0, str(DEPLOY))
from ebs_lifecycle import lock_volume
from replica_follower import Follower, LifecycleError, UpstreamUnavailable, follow


class FollowerTests(unittest.TestCase):
    def test_follow_retries_transport_but_stops_on_integrity_failure(self):
        replica = Mock()
        replica.advance.side_effect = [
            UpstreamUnavailable("disconnected"),
            UpstreamUnavailable("still disconnected"),
            {"slot": 1, "end": 80},
            UpstreamUnavailable("disconnected again"),
            LifecycleError("invalid segment"),
        ]
        with (patch("replica_follower.time.sleep") as sleep,
              patch("builtins.print"),
              self.assertRaisesRegex(LifecycleError, "invalid segment")):
            follow(replica, 0.25)
        self.assertEqual([entry.args for entry in sleep.call_args_list], [(1,), (2,), (1,)])

    def test_follow_reports_the_cursor_before_the_configured_page_delay(self):
        replica = Mock()
        cursor = {"slot": 1, "end": 80}
        replica.advance.side_effect = [cursor, None, LifecycleError("invalid segment")]
        observed = []

        with (patch("builtins.print", side_effect=lambda value, **_: observed.append(json.loads(value))),
              patch("replica_follower.time.sleep", side_effect=observed.append),
              self.assertRaisesRegex(LifecycleError, "invalid segment")):
            follow(replica, 0.25, page_delay=0.1)

        self.assertEqual(observed, [cursor, 0.1, 0.25])

    def test_failed_apply_leaves_current_archive_and_retry_advances_once(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            seed = root / "seed"
            seed.write_text("30")
            inbox = root / "inbox"
            inbox.mkdir(mode=0o700)
            crashed = True
            calls = []

            def call(command, *args, guard):
                os.fstat(guard)
                calls.append(command)
                if command == "encrypted-verify":
                    return json.dumps({"verified_log_bytes": int(args[0].read_text())})
                base, delta, destination, *_ = args
                assert not destination.exists()
                end = int(base.read_text()) + int(delta.read_text())
                fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as file:
                    file.write(str(end))
                if crashed:
                    raise LifecycleError("crash after apply")
                return json.dumps({"verified_log_bytes": end})

            def reopen():
                return Follower(root, inbox, call, 100, 1000)

            self.assertEqual(reopen().initialize(seed), {"slot": 0, "end": 30})
            idle = reopen()
            with patch.object(idle, "sync", wraps=idle.sync) as sync:
                self.assertIsNone(idle.advance())
                self.assertIsNone(idle.advance())
                sync.assert_called_once()
            (inbox / "segment-30.emda").write_text("12")
            with self.assertRaises(LifecycleError):
                reopen().advance()
            self.assertEqual(reopen().status(), {"slot": 0, "end": 30})
            self.assertEqual(reopen().archive(0).read_text(), "30")
            self.assertEqual(reopen().archive(1).read_text(), "42")
            crashed = False
            self.assertEqual(reopen().advance(), {"slot": 1, "end": 42})
            self.assertIsNone(reopen().advance())
            (inbox / "segment-42.emda").write_text("3")
            self.assertEqual(reopen().advance(), {"slot": 0, "end": 45})
            self.assertEqual(calls.count("encrypted-verify"), 1)

            def fetch(start, destination, cap, guard):
                self.assertEqual(start, 45)
                self.assertEqual(cap, 100)
                self.assertFalse(destination.exists())
                os.fstat(guard)
                destination.write_text("5")
                return True

            remote = Follower(root, inbox, call, 100, 1000, fetch=fetch)
            crashed = True
            with self.assertRaises(LifecycleError):
                remote.advance()
            self.assertEqual(remote.status(), {"slot": 0, "end": 45})
            crashed = False
            self.assertEqual(remote.advance(), {"slot": 1, "end": 50})
            self.assertFalse((root / ".upstream.segment").exists())
            self.assertFalse((inbox / "segment-45.emda").exists())
            self.assertTrue((inbox / "segment-42.emda").exists())

    def test_child_pins_replica_lock_after_parent_is_killed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            child = root / "child"
            child.write_text(
                f"#!{sys.executable}\n"
                "from pathlib import Path\n"
                "import time\n"
                "Path('started').touch()\n"
                "for _ in range(100):\n"
                "    if Path('release').exists(): break\n"
                "    time.sleep(0.05)\n"
            )
            child.chmod(0o700)
            script = (
                "from pathlib import Path\n"
                "from ebs_lifecycle import lock_volume\n"
                "from replica_follower import operator\n"
                "with lock_volume(Path('.'), 'follower') as guard:\n"
                "    operator(Path('child'), Path('key'), 10)('encrypted-verify', "
                "'archive', 1000, guard=guard)\n"
            )
            with subprocess.Popen([sys.executable, "-c", script], cwd=root,
                                  env={**os.environ, "PYTHONPATH": str(DEPLOY)}) as parent:
                try:
                    deadline = time.monotonic() + 3
                    while not (root / "started").exists():
                        self.assertIsNone(parent.poll())
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.02)
                    parent.kill()
                    parent.wait(timeout=3)
                    with self.assertRaises(LifecycleError), lock_volume(root, "follower"):
                        pass
                finally:
                    (root / "release").touch()
            deadline = time.monotonic() + 3
            while True:
                try:
                    with lock_volume(root, "follower"):
                        break
                except LifecycleError:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)
