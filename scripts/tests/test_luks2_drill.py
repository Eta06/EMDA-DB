"""Offline checks for luks2_project_volume.sh. No privileges, devices or mounts.

These do not exercise LUKS2 or project-maintenance. Set EMDA_SERVER to a built
emda-server to also run the drill's data client against a plain local project.
"""
import json
import os
from pathlib import Path
import re
import select
import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("luks2_project_volume.sh")
SOURCE = SCRIPT.read_text(encoding="utf-8")
MARKERS = ["drill-marker-for-kv", "drill-marker-for-sql"]


def heredoc(tag):
    found, = re.findall(rf"<<'{tag}'\n(.*?)^{tag}$", SOURCE, re.M | re.S)
    return found


def functions(*names):
    blocks = []
    for name in names:
        found, = re.findall(rf"^{name}\(\) \{{\n.*?^\}}\n", SOURCE, re.M | re.S)
        blocks.append(found)
    return "".join(blocks)


def bash(program, **env):
    return subprocess.run(["bash", "-c", "set -euo pipefail\n" + program],
                          capture_output=True, text=True, timeout=30,
                          env=dict(os.environ, **env))


def python(tag, *args):
    return subprocess.run([sys.executable, "-I", "-", *map(str, args)],
                          input=heredoc(tag), capture_output=True, text=True,
                          encoding="utf-8", timeout=60)


class Scratch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)


class SyntaxAndConfigTest(Scratch):
    def test_shell_and_embedded_python_parse(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
        for tag in ("CONFIG", "CLIENT", "PLACEMENT", "KEYS"):
            compile(heredoc(tag), tag, "exec")

    def test_jobs_cover_both_stores_on_one_bound_project(self):
        self.assertEqual(python("CONFIG", self.root, "uuid-under-test").returncode, 0)
        project, = json.loads((self.root / "server.json").read_text())["projects"]
        self.assertEqual(project["luks2_volume_uuid"], "uuid-under-test")
        wrong, = json.loads((self.root / "wrong-uuid.json").read_text())["projects"]
        self.assertNotEqual(wrong["luks2_volume_uuid"], "uuid-under-test")
        for store in ("data", "sql"):
            for operation in ("backup", "restore"):
                job = json.loads((self.root / f"{operation}-{store}.json").read_text())
                self.assertEqual((job["store"], job["job"]["operation"]), (store, operation))


class CleanupTest(Scratch):
    def run_cleanup(self, failing=""):
        log = self.root / "log"
        log.write_text("")
        result = bash(functions("stop_server", "retained", "cleanup") + r"""
server_pid='' mapped=true mounted=true loop=/dev/loop-test
volume=/test/volume mapper=test-mapper scratch=/test/scratch cryptsetup=cryptsetup
mountpoint() { [[ "$mounted" == true ]]; }
sudo() {
    shift
    echo "$*" >>"$LOG"
    if [[ -n "$FAILING" && " $* " == *" $FAILING "* ]]; then return 1; fi
    if [[ "$1" == umount ]]; then mounted=false; fi
}
rm() { echo "rm $*" >>"$LOG"; }
status=0
cleanup || status=$?
echo "status $status"
if [[ "$status" == 0 ]]; then cleanup; fi
""", LOG=str(log), FAILING=failing)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result, log.read_text().splitlines()

    def test_releases_in_order_and_can_run_twice(self):
        result, calls = self.run_cleanup()
        self.assertIn("status 0", result.stdout)
        remove = "rm -rf --one-file-system -- /test/scratch"
        self.assertEqual(calls, ["umount /test/volume", "cryptsetup close test-mapper",
                                 "losetup -d /dev/loop-test", remove, remove])

    def test_any_release_failure_keeps_scratch(self):
        for failing, attempted in (("umount", 1), ("close", 2), ("losetup", 3)):
            with self.subTest(failing=failing):
                result, calls = self.run_cleanup(failing)
                self.assertIn("status 1", result.stdout)
                self.assertIn("cleanup incomplete: kept /test/scratch", result.stderr)
                self.assertEqual(len(calls), attempted, calls)
                self.assertFalse(any(call.startswith("rm ") for call in calls))


class AssertionHelperTest(Scratch):
    def test_refusal_needs_both_exit_one_and_the_reason(self):
        fake = self.root / "server"
        fake.write_text('#!/bin/sh\necho "$MESSAGE" >&2\nexit "$CODE"\n')
        fake.chmod(0o700)
        program = functions("refuse") + """
timeout() { shift; "$@"; }
binary=$ROOT/server scratch=$ROOT
refuse "authentication failed" project-maintenance
"""
        for code, message, accepted in (("1", "authentication failed", True),
                                        ("0", "authentication failed", False),
                                        ("1", "No such file or directory", False)):
            with self.subTest(code=code, message=message):
                result = bash(program, ROOT=str(self.root), CODE=code, MESSAGE=message)
                self.assertEqual(result.returncode == 0, accepted, result.stderr)

    def test_plaintext_scan_fails_on_a_marker_or_a_scan_error(self):
        program = functions("fail", "assert_no_plaintext_outside_volume") + """
scratch=$ROOT marker=$KV sql_marker=$SQL
assert_no_plaintext_outside_volume
"""
        def scan(root):
            return bash(program, ROOT=str(root), KV=MARKERS[0], SQL=MARKERS[1]).returncode

        (self.root / "disk.img").write_bytes(b"\0ciphertext\xff")
        self.assertEqual(scan(self.root), 0)
        self.assertNotEqual(scan(self.root / "missing"), 0)
        for marker in MARKERS:
            with self.subTest(marker=marker):
                (self.root / "leak").write_bytes(b"\0" + marker.encode())
                self.assertNotEqual(scan(self.root), 0)

    def test_placement_rejects_an_unmounted_volume(self):
        volume = self.root / "volume"
        volume.mkdir(mode=0o700)
        result = python("PLACEMENT", volume, volume)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("volume is not mounted", result.stderr)

    def test_key_material_on_the_volume_is_rejected(self):
        volume = self.root / "volume"
        volume.mkdir()
        for number, name in enumerate(("key", "wrong-key", "archive.key", "wrong-archive.key")):
            (self.root / name).write_bytes(bytes([number + 1]) * 32)
        (volume / "records.log").write_bytes(b"record")
        self.assertEqual(python("KEYS", self.root, volume).returncode, 0)
        (volume / "copied").write_bytes(b"prefix" + bytes([3]) * 32)
        result = python("KEYS", self.root, volume)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("key material", result.stderr)


@unittest.skipUnless(os.environ.get("EMDA_SERVER") and ssl.HAS_TLSv1_3
                     and shutil.which("openssl"),
                     "needs EMDA_SERVER, openssl and a Python with TLS 1.3")
class DataClientTest(Scratch):
    """Plain project and generic restore CLI; no volume or maintenance checks."""

    def command(self, *args):
        return subprocess.run([self.binary, *map(str, args)], capture_output=True,
                              text=True, timeout=60, umask=0o077)

    def client(self, phase):
        server = subprocess.Popen([self.binary, str(self.root / "server.json")],
                                  stdout=subprocess.PIPE, text=True, umask=0o077)
        try:
            self.assertTrue(select.select([server.stdout], [], [], 15)[0], "no READY")
            port = server.stdout.readline().strip().rsplit(":", 1)[1]
            source = heredoc("CLIENT")
            volume_check = 'assert send("project_status")["luks2_volume_required"]\n'
            self.assertEqual(source.count(volume_check), 1)
            result = subprocess.run(
                [sys.executable, "-I", "-", str(self.root), port, phase, *MARKERS],
                input=source.replace(volume_check, ""), capture_output=True,
                text=True, encoding="utf-8", timeout=60)
            self.assertEqual(result.returncode, 0, f"{phase}: {result.stderr}")
        finally:
            server.terminate()
            server.wait(timeout=15)
            server.stdout.close()

    def test_backup_state_survives_wrong_key_restore_and_reopen(self):
        self.binary = str(Path(os.environ["EMDA_SERVER"]).resolve(strict=True))
        self.root.chmod(0o700)
        self.assertEqual(python("CONFIG", self.root, "unused").returncode, 0)
        config = json.loads((self.root / "server.json").read_text())
        for name in ("max_volume_bytes", "luks2_volume_uuid"):
            del config["projects"][0][name]
        (self.root / "server.json").write_text(json.dumps(config))
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
             "-keyout", str(self.root / "tls-key.pem"),
             "-out", str(self.root / "tls-cert.pem")],
            check=True, capture_output=True, timeout=60)
        for name, byte in (("archive.key", b"a"), ("wrong-archive.key", b"w")):
            (self.root / name).write_bytes(byte * 32)
            (self.root / name).chmod(0o600)
        project = self.root / "projects/app"
        for folder in (self.root / "projects", project):
            folder.mkdir(mode=0o700, exist_ok=True)

        self.client("write")
        for store in ("data", "sql"):
            backup = self.command("encrypted-backup", project / store,
                                  self.root / f"{store}.emda", self.root / "archive.key")
            self.assertEqual(backup.returncode, 0, backup.stderr)
        self.client("mutate")
        self.client("mutated")
        recovery = self.root / "recovery"
        recovery.mkdir(mode=0o700)
        for store in ("data", "sql"):
            refused = self.command("encrypted-restore", self.root / f"{store}.emda",
                                   recovery / store, self.root / "wrong-archive.key")
            self.assertEqual(refused.returncode, 1)
            self.assertIn("encrypted backup authentication or cryptography failed",
                          refused.stderr)
            self.assertEqual(list(recovery.iterdir()), [])
        for store in ("data", "sql"):
            restored = self.command("encrypted-restore", self.root / f"{store}.emda",
                                    recovery / store, self.root / "archive.key")
            self.assertEqual(restored.returncode, 0, restored.stderr)
            (project / store).rename(project / f"retired-{store}")
            (recovery / store).rename(project / store)
        self.client("restored")
        self.client("reopen")


if __name__ == "__main__":
    unittest.main()
