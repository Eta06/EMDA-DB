"""Offline checks for luks2_project_volume.sh. No privileges, devices or mounts.

These do not exercise LUKS2 or project-maintenance. Set EMDA_SERVER to a built
emda-server to also run the drill's data client against a plain local project,
and its native and economy sequences with the volume and its boundary checks emulated.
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
from unittest.mock import patch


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
        for tag in ("CONFIG", "FINGERPRINT", "CLIENT", "PLACEMENT", "KEYS"):
            compile(heredoc(tag), tag, "exec")

    def test_hybrid_policy_applies_to_every_server_profile(self):
        for flag in ("0", "1"):
            with patch.dict(os.environ, EMDA_LUKS_STRICT_TLS=flag):
                self.assertEqual(python("CONFIG", self.root, "unit").returncode, 0)
            for name in ("server", "native", "native-idle", "economy"):
                config = json.loads((self.root / f"{name}.json").read_text())
                self.assertIs(config["require_hybrid_kex"], flag == "1")

    def test_jobs_cover_both_stores_on_one_bound_project(self):
        self.assertEqual(python("CONFIG", self.root, "uuid-under-test").returncode, 0)
        project, = json.loads((self.root / "server.json").read_text())["projects"]
        self.assertEqual(project["luks2_volume_uuid"], "uuid-under-test")
        wrong, = json.loads((self.root / "wrong-uuid.json").read_text())["projects"]
        self.assertNotEqual(wrong["luks2_volume_uuid"], "uuid-under-test")
        for store in ("data", "sql"):
            for operation in ("backup", "restore"):
                for prefix, name in (("", "drill"), ("native-", "native")):
                    job = json.loads(
                        (self.root / f"{operation}-{prefix}{store}.json").read_text())
                    self.assertEqual((job["store"], job["name"], job["job"]["operation"]),
                                     (store, name, operation))

    def test_native_adds_only_a_store_key_and_idle_timeout(self):
        self.assertEqual(python("CONFIG", self.root, "uuid-under-test").returncode, 0)
        ordinary = json.loads((self.root / "server.json").read_text())
        for suffix, key in (("", "store.key"), ("-wrong", "wrong-store.key"),
                            ("-absent", "absent-store.key")):
            for idle in ("", "-idle"):
                native = json.loads((self.root / f"native{idle}{suffix}.json").read_text())
                project, = native["projects"]
                self.assertEqual(project.pop("store_key_file"), str(self.root / key))
                self.assertEqual(project.pop("idle_timeout_ms", None), 1000 if idle else None)
                self.assertEqual(native, ordinary)

    def test_economy_adds_only_its_settings_to_the_same_bound_project(self):
        self.assertEqual(python("CONFIG", self.root, "uuid-under-test").returncode, 0)
        ordinary = json.loads((self.root / "server.json").read_text())
        economy = json.loads((self.root / "economy.json").read_text())
        for name in ("economy_data_bytes", "economy_documents", "economy_sql"):
            self.assertNotIn(name, ordinary["projects"][0])
            self.assertTrue(economy["projects"][0].pop(name))
        self.assertEqual(economy, ordinary)
        for operation in ("backup", "restore"):
            job = json.loads((self.root / f"{operation}-economy.json").read_text())
            self.assertEqual((job["store"], job["name"], job["job"]["operation"]),
                             ("data", "economy", operation))


class CleanupTest(Scratch):
    def run_cleanup(self, failing="", covered=False):
        log = self.root / "log"
        log.write_text("")
        result = bash(functions("stop_server", "retained", "cleanup") + r"""
server_pid='' mapped=true mounted=true loop=/dev/loop-test
volume=/test/volume mapper=test-mapper scratch=/test/scratch cryptsetup=cryptsetup
mountpoint() {
    if [[ "$2" == */recovery ]]; then [[ "$COVERED" == true ]]; else [[ "$mounted" == true ]]; fi
}
sudo() {
    shift
    echo "$*" >>"$LOG"
    if [[ -n "$FAILING" && " $* " == *" $FAILING "* ]]; then return 1; fi
    case "$*" in
        "umount $volume/recovery") COVERED=false ;;
        "umount $volume") mounted=false ;;
    esac
}
rm() { echo "rm $*" >>"$LOG"; }
status=0
cleanup || status=$?
echo "status $status"
if [[ "$status" == 0 ]]; then cleanup; fi
""", LOG=str(log), FAILING=failing, COVERED=str(covered).lower())
        self.assertEqual(result.returncode, 0, result.stderr)
        return result, log.read_text().splitlines()

    def test_releases_in_order_and_can_run_twice(self):
        result, calls = self.run_cleanup()
        self.assertIn("status 0", result.stdout)
        remove = "rm -rf --one-file-system -- /test/scratch"
        self.assertEqual(calls, ["umount /test/volume", "cryptsetup close test-mapper",
                                 "losetup -d /dev/loop-test", remove, remove])

    def test_a_mount_over_the_recovery_directory_goes_first(self):
        result, calls = self.run_cleanup(covered=True)
        self.assertIn("status 0", result.stdout)
        self.assertEqual(calls[:2], ["umount /test/volume/recovery", "umount /test/volume"])
        result, calls = self.run_cleanup("umount", covered=True)
        self.assertIn("status 1", result.stdout)
        self.assertEqual(calls, ["umount /test/volume/recovery"])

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

    def test_refusal_that_changes_the_volume_is_rejected(self):
        volume = self.root / "volume"
        volume.mkdir()
        (volume / "records.log").write_bytes(b"record")
        fake = self.root / "server"
        program = functions("fail", "refuse", "fingerprint", "refuse_unchanged") + """
timeout() { shift; "$@"; }
python3() { "$PYTHON" "$@"; }
binary=$ROOT/server scratch=$ROOT volume=$ROOT/volume
refuse_unchanged "refused" "$volume"
"""
        for change, accepted in ((":", True),
                                 ('printf x >>"$1/records.log"', False),
                                 ('chmod 0640 "$1/records.log"', False),
                                 ('ln "$1/records.log" "$1/linked"', False),
                                 ('mkdir "$1/recovery"', False),
                                 ('cp "$1/records.log" "$1/n" && mv "$1/n" "$1/records.log"',
                                  False)):
            with self.subTest(change=change):
                fake.write_text(f"#!/bin/sh\n{change}\necho refused >&2\nexit 1\n")
                fake.chmod(0o700)
                result = bash(program, ROOT=str(self.root), PYTHON=sys.executable)
                self.assertEqual(result.returncode == 0, accepted, result.stderr)
                if not accepted:
                    self.assertIn("a refusal changed the project volume", result.stderr)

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
        names = ("key", "wrong-key", "archive.key", "wrong-archive.key", "store.key",
                 "wrong-store.key")
        for number, name in enumerate(names):
            (self.root / name).write_bytes(bytes([number + 1]) * 32)
        (volume / "records.log").write_bytes(b"record")
        self.assertEqual(python("KEYS", self.root, volume).returncode, 0)
        for number, name in enumerate(names):
            with self.subTest(name=name):
                (volume / "copied").write_bytes(b"prefix" + bytes([number + 1]) * 32)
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
                [sys.executable, "-I", "-", str(self.root), port, phase, *MARKERS,
                 "server"],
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


# Stands in for emda-server where macOS or a plain directory cannot satisfy the
# volume guard. Everything else, including backup, restore and rebuild, is real.
EMULATED_VOLUME = r"""
import json, os, pathlib, signal, sys
binary, root, *args = sys.argv[1:]
volume = pathlib.Path(root, "scratch/projects/app")
mounted = pathlib.Path(root, "mounted").exists()

def refuse(message):
    sys.exit(f"emulated: {message}")

if args[0] == "rebuild-economy-data" and len(args) == 4:
    assert args[2] == "--luks2-volume-uuid"
    if not mounted or args[3] != "uuid-under-test":
        refuse("project volume does not match its LUKS2 UUID")
    args = args[:2]
if args[0] == "project-maintenance":
    if not mounted:
        refuse("maintenance requires a dedicated project filesystem")
    job = json.loads(pathlib.Path(args[2]).read_text())
    project, = json.loads(pathlib.Path(args[1]).read_text())["projects"]
    key = project.get("store_key_file")
    options = ["--store-key-file", key] if key else []
    archive = volume / f"archives/{job['store']}-{job['name']}.emda"
    if job["job"]["operation"] == "backup":
        archive.parent.mkdir(mode=0o700, exist_ok=True)
        args = ["encrypted-backup", str(volume / job["store"]), str(archive), args[3], *options]
    else:
        if archive.is_symlink():
            refuse("archive is outside the project boundary")
        recovery = volume / "recovery"
        if recovery.is_symlink() or pathlib.Path(root, "covered").exists():
            refuse("maintenance directory is outside the project boundary")
        recovery.mkdir(mode=0o700, exist_ok=True)
        args = ["encrypted-restore", str(archive),
                str(recovery / f"{job['store']}-{job['name']}"), args[3], *options]
elif args[0].endswith(".json") and not mounted:
    refuse("bounded projects require a dedicated filesystem")
# Python ignores this signal, and an ignored signal stays ignored across exec.
signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
os.execv(binary, [binary, *args])
"""


@unittest.skipUnless(os.environ.get("EMDA_SERVER") and ssl.HAS_TLSv1_3
                     and shutil.which("openssl"),
                     "needs EMDA_SERVER, openssl and a Python with TLS 1.3")
class ProfileDrillTest(Scratch):
    """The script's own native and economy drills on a plain directory, not LUKS2."""

    def run_drill(self, body):
        root = self.root.resolve()
        scratch = root / "scratch"
        volume = scratch / "projects/app"
        for folder in (scratch, volume.parent, volume):
            folder.mkdir(mode=0o700)
        (root / "mounted").touch()
        self.assertEqual(python("CONFIG", scratch, "unused").returncode, 0)
        for path in [scratch / "server.json", scratch / "economy.json",
                     *scratch.glob("native*.json")]:
            config = json.loads(path.read_text())
            for field in ("max_volume_bytes", "luks2_volume_uuid"):
                del config["projects"][0][field]
            path.write_text(json.dumps(config))
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
             "-keyout", str(scratch / "tls-key.pem"), "-out", str(scratch / "tls-cert.pem")],
            check=True, capture_output=True, timeout=60)
        for name, byte in (("archive.key", b"a"), ("wrong-archive.key", b"w"),
                           ("store.key", b"s"), ("wrong-store.key", b"x")):
            (scratch / name).write_bytes(byte * 32)
            (scratch / name).chmod(0o600)
        (root / "emulated.py").write_text(EMULATED_VOLUME)
        server = root / "emda-server"
        server.write_text('#!/bin/sh\nexec "$PYTHON" -I "$ROOT/emulated.py" '
                          '"$SERVER" "$ROOT" "$@"\n')
        server.chmod(0o700)
        names = ("fail", "stop_server", "refuse", "fingerprint", "refuse_unchanged",
                 "maintain", "start_server", "run_client", "exercise_store",
                 "assert_no_plaintext_outside_volume", "native_drill", "interrupt_restore",
                 "economy_drill")
        source = functions(*names)
        volume_check = 'assert send("project_status")["luks2_volume_required"]\n'
        self.assertEqual(source.count(volume_check), 1)
        return volume, subprocess.run(
            ["bash", "-c", "set -euo pipefail\numask 077\n"
             + source.replace(volume_check, "") + r"""
# macOS has no timeout command. The alarm survives exec.
timeout() {
    "$PYTHON" -I -c 'import os, signal, sys
signal.alarm(int(sys.argv[1]))
os.execv(sys.argv[2], sys.argv[2:])' "$@"
}
python3() { "$PYTHON" "$@"; }
unmount_volume() { rm "$ROOT/mounted"; mv "$volume" "$ROOT/locked"; mkdir "$volume"; }
lock_volume() { unmount_volume; }
open_volume() { :; }
mount_volume() { rmdir "$volume"; mv "$ROOT/locked" "$volume"; : >"$ROOT/mounted"; }
mount_outside() { : >"$ROOT/covered"; }
unmount_outside() { rm "$ROOT/covered"; }
# Only the device comparison needs a mount.
assert_on_volume() {
    local path
    for path in "$@"; do
        [[ -e "$path" && ! -L "$path" && -O "$path" ]] || fail "not placed: $path"
        [[ "$(ls -ld "$path")" == ?rw?------* ]] || fail "not private: $path"
    done
}
uuid=uuid-under-test binary=$ROOT/emda-server scratch=$ROOT/scratch server_pid=''
volume=$scratch/projects/app marker=$KV sql_marker=$SQL
trap stop_server EXIT
# The ordinary drill leaves these behind.
mkdir "$volume/archives" "$volume/recovery"
""" + body],
            capture_output=True, text=True, timeout=300,
            env=dict(os.environ, ROOT=str(root), PYTHON=sys.executable, KV=MARKERS[0],
                     SQL=MARKERS[1],
                     SERVER=str(Path(os.environ["EMDA_SERVER"]).resolve(strict=True))))

    def test_backup_refusals_restore_rebuild_and_reopen(self):
        volume, result = self.run_drill(
            "exercise_store write\neconomy_drill\necho drill complete\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("drill complete", result.stdout)
        self.assertEqual({path.name for path in volume.iterdir()},
                         {"data", "sql", "archives", "recovery", "retired-economy",
                          "ordinary-data", "ordinary-sql"})

    def test_native_refusals_interruption_restore_and_cold_wake(self):
        volume, result = self.run_drill(
            "exercise_store write\nnative_drill\nexercise_store mutate\necho drill complete\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("drill complete", result.stdout)
        stores = {f"{prefix}{store}" for store in ("data", "sql")
                  for prefix in ("", "native-", "retired-native-", "wrong-key-", "interrupted-")}
        self.assertEqual({path.name for path in volume.iterdir()},
                         stores | {"archives", "recovery"})
        self.assertEqual(list((volume / "recovery").iterdir()), [])

    def test_native_drill_catches_a_missing_control(self):
        for change, message in (
                ('cp "$scratch/store.key" "$scratch/wrong-store.key"', "expected refusal"),
                ("ulimit() { :; }", "restore was not interrupted")):
            with self.subTest(change=change):
                with tempfile.TemporaryDirectory() as folder:
                    self.root = Path(folder)
                    _, result = self.run_drill(
                        f"{change}\nexercise_store write\nnative_drill\necho drill complete\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("drill complete", result.stdout)
                self.assertIn(message, result.stderr)

    def test_skipping_the_rebuild_is_caught(self):
        _, result = self.run_drill(
            'timeout() { local limit=$1; shift; '
            '[[ "$limit $2" == "60 rebuild-economy-data" ]] || "$@"; }\n'
            "exercise_store write\neconomy_drill\necho drill complete\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("drill complete", result.stdout)
        self.assertIn("the rebuild left unexpected files", result.stderr)


if __name__ == "__main__":
    unittest.main()
