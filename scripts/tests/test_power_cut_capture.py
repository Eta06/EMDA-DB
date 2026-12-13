"""Synthetic Linux procfs and sysfs fixtures. No device or worker needed."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import power_cut_capture as host


class CaptureTests(unittest.TestCase):
    @staticmethod
    def write(path, contents):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.proc = root / "proc"
        self.sysfs = root / "sys"
        self.process = self.proc / "123"
        self.point = root / "lab disk"
        self.store = self.point / "private-store"
        self.store.mkdir(parents=True)
        self.log = self.store / "records.log"
        self.write(self.log, "private data")
        self.fd = self.process / "fd/9"
        self.fd.parent.mkdir(parents=True)
        (self.fd.parent / "8").symlink_to(self.store / "gone")
        self.fd.symlink_to(self.log)
        self.fdinfo = self.process / "fdinfo/9"
        self.write(self.fdinfo, f"pos:\t0\nflags:\t02100002\nmnt_id:\t34\nino:\t{self.log.stat().st_ino}\n")
        dev = self.store.stat().st_dev
        self.device = f"{os.major(dev)}:{os.minor(dev)}"
        self.controller = self.sysfs / "devices/pci/nvme/nvme0"
        self.ns = self.controller / "nvme0n1"
        self.block = self.ns / "nvme0n1p2"
        self.link = self.sysfs / "dev/block" / self.device
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to(self.block)
        self.write(self.block / "dev", self.device)
        self.write(self.block / "partition", "2\n")
        self.write(self.controller / "model", " SAMSUNG MZVLQ1T0HBLB-00B  \n")
        self.write(self.controller / "firmware_rev", "HPS1NFXV\n")
        self.write(self.controller / "serial", "private-serial")
        self.write(self.ns / "queue/write_cache", "write back\n")
        self.write(self.proc / "sys/kernel/random/boot_id", "37d04a54-d0b1-4379-9958-2816ae2b0546\n")
        self.write(self.proc / "device-tree/model", "Raspberry Pi 5 Model B Rev 1.1\0")
        self.write(self.proc / "sys/kernel/osrelease", "6.12.34+rpt-rpi-2712\n")
        self.write(self.process / "cmdline", "private-token")
        self.write(self.process / "exe", "server")
        self.write(self.proc / "self/ns/mnt", "mnt")
        (self.process / "ns").mkdir()
        (self.process / "ns/mnt").symlink_to(self.proc / "self/ns/mnt")
        for folder in (self.process, self.proc / "self"):
            (folder / "root").symlink_to(root)
        self.mountinfo = self.process / "mountinfo"
        point = str(self.point).replace(" ", r"\040")
        self.mount = f"34 1 {self.device} / {point} rw,noatime shared:2 - ext4 /dev/nvme0n1p2 rw,commit=5\n"
        self.write(self.mountinfo, "1 0 0:999 / / rw - tmpfs tmpfs rw\n" + self.mount)

    def capture(self):
        return host.capture("123", self.store, proc=self.proc, sysfs=self.sysfs)

    def test_partition_and_escaped_mount_point(self):
        result = self.capture()
        self.assertIsNone(host.validate_capture(result))
        self.assertEqual(result, {
            "boot_id": "37d04a54-d0b1-4379-9958-2816ae2b0546",
            "binary_sha256": hashlib.sha256(b"server").hexdigest(),
            "log_inode": str(self.log.stat().st_ino), "log_access": "writable",
            "device": "/dev/nvme0n1p2", "model": "SAMSUNG MZVLQ1T0HBLB-00B",
            "machine": "Raspberry Pi 5 Model B Rev 1.1", "kernel": "6.12.34+rpt-rpi-2712",
            "firmware": "HPS1NFXV", "filesystem": "ext4", "write_cache": "write back",
            "mount_options": "rw,noatime,commit=5",
        })
        out = io.StringIO()
        with patch.object(host.sys, "platform", "linux"), patch.object(host, "capture", return_value=result), \
                contextlib.redirect_stdout(out):
            self.assertEqual(host.main(["123", str(self.store)]), 0)
        self.assertEqual(json.loads(out.getvalue()), result)
        self.assertNotIn("private", out.getvalue())

    def test_whole_device_and_root_alias(self):
        self.write(self.mountinfo, f"34 0 {self.device} / / rw,noatime - ext4 /dev/root rw\n")
        self.link.unlink()
        self.link.symlink_to(self.ns)
        self.write(self.ns / "dev", self.device)
        self.write(self.ns / "queue/write_cache", "write through")
        self.assertEqual(self.capture()["device"], "/dev/nvme0n1")

    def test_invalid_mounts_and_ambiguous_devices(self):
        for invalid in (self.mount + self.mount, self.mount.replace(" / ", " /bind "),
                        self.mount.replace("ext4", "overlay"), self.mount.replace("rw,noatime", "ro"),
                        self.mount.replace("nvme0n1p2", "nvme0n1p3"), self.mount.replace(self.device, "0:999"),
                        self.mount.replace("commit=5", "password=private"), self.mount.replace("disk", "disk2"),
                        self.mount + f"1 0 {self.device} / / rw - ext4 /dev/root rw\n", ""):
            with self.subTest(invalid=invalid):
                self.write(self.mountinfo, invalid)
                with self.assertRaises(ValueError):
                    self.capture()

    def test_reject_mismatched_partition_device_missing_firmware_and_other_namespace(self):
        for path, value in ((self.block / "dev", "0:999"), (self.block / "partition", "3"),
                            (self.ns / "queue/write_cache", "unknown"), (self.controller / "firmware_rev", "")):
            saved = path.read_text()
            self.write(path, value)
            with self.assertRaises(ValueError):
                self.capture()
            self.write(path, saved)
        (self.process / "ns/mnt").unlink()
        self.write(self.process / "ns/mnt", "another")
        with self.assertRaises(ValueError):
            self.capture()

    def test_reject_virtual_controller_and_missing_firmware(self):
        (self.controller / "firmware_rev").unlink()
        with self.assertRaises(FileNotFoundError):
            self.capture()
        self.write(self.controller / "firmware_rev", "HPS1NFXV")
        virtual = self.sysfs / "devices/virtual/nvme/nvme0"
        virtual.parent.mkdir(parents=True)
        self.controller.rename(virtual)
        self.link.unlink()
        self.link.symlink_to(virtual / self.ns.name / self.block.name)
        with self.assertRaises(ValueError):
            self.capture()

    def test_reject_closed_wrong_or_aliased_log(self):
        self.fd.unlink()
        with self.assertRaises(ValueError):
            self.capture()
        other = self.point / "other"
        self.write(other, "private data")
        self.fd.symlink_to(other)
        with self.assertRaises(ValueError):
            self.capture()
        self.log.unlink()
        os.link(other, self.log)
        with self.assertRaises(ValueError):
            self.capture()
        self.log.unlink()
        self.log.symlink_to(other)
        with self.assertRaises(ValueError):
            self.capture()

    @unittest.skipUnless(sys.platform == "linux", "requires Linux procfs")
    def test_live_descriptor_access_and_mount(self):
        process = Path("/proc/self")
        with self.log.open("rb"):
            with self.assertRaises(ValueError):
                host.open_log_inode(process, self.store)
            with self.log.open("r+b") as writer:
                info = (process / "fdinfo" / str(writer.fileno())).read_text()
                mount = next(row.split()[1] for row in info.splitlines() if row.startswith("mnt_id:"))
                self.assertEqual(host.open_log_inode(process, self.store, mount),
                                 str(self.log.stat().st_ino))
                with self.assertRaises(ValueError):
                    host.open_log_inode(process, self.store, str(int(mount) + 1))
        self.assertEqual(self.log.read_text(), "private data")

    def test_requires_writable_descriptor_on_captured_mount(self):
        good = self.fdinfo.read_text()
        for bad in (good.replace("02100002", "02100000"), good.replace("02100002", "010000000"),
                    good.replace("02100002", "8"), good.replace("mnt_id:\t34", "mnt_id:\t35"),
                    good.replace("ino:", "other:"), good + "flags: 02\n", good + "ino: 7\n", ""):
            with self.subTest(info=bad), self.assertRaises(ValueError):
                self.write(self.fdinfo, bad)
                self.capture()
        self.fdinfo.unlink()
        with self.assertRaises(ValueError):
            self.capture()
        # A reader on the same inode does not mask a separate writer.
        self.write(self.fdinfo, good.replace("02100002", "00"))
        (self.fd.parent / "10").symlink_to(self.log)
        self.write(self.fdinfo.parent / "10", good.replace("02100002", "0100001"))
        self.assertEqual(self.capture()["log_access"], "writable")

    def test_reject_log_replaced_between_snapshots(self):
        original = host.open_log_inode

        def replace(*args):
            result = original(*args)
            replacement = self.store / "replacement"
            self.write(replacement, "new log")
            replacement.replace(self.log)
            return result

        with patch.object(host, "open_log_inode", side_effect=replace), self.assertRaises(ValueError):
            self.capture()

    def test_process_executable_changed_mid_capture(self):
        original = host.mount_for

        def replace(*args):
            self.write(self.process / "different", "server")
            (self.process / "different").replace(self.process / "exe")
            return original(*args)

        with patch.object(host, "mount_for", side_effect=replace), self.assertRaises(ValueError):
            self.capture()

    def test_reject_malformed_capture(self):
        valid = self.capture()
        for key in valid:
            for value in (None, True, 5, "", " ", "a\nb"):
                with self.assertRaises(ValueError):
                    host.validate_capture({**valid, key: value})
        for invalid in (None, [], {}, dict(valid, serial="private"), dict(valid, boot_id="missing"),
                        dict(valid, binary_sha256="x" * 64), dict(valid, device="/dev/dm-0"),
                        dict(valid, mount_options="ro")):
            with self.assertRaises(ValueError):
                host.validate_capture(invalid)

    def test_cli_refusals_have_no_sensitive_paths(self):
        with patch.object(host.sys, "platform", "linux"), patch.object(
                host, "capture", side_effect=OSError("private-token")):
            for args in ([], ["123", "private-store"]):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertNotEqual(host.main(args), 0)
                self.assertEqual(out.getvalue(), "")
                self.assertNotIn("private", err.getvalue())
