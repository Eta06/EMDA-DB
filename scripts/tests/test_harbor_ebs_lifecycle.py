import importlib.util
from pathlib import Path
import tempfile
import unittest

MODULE_PATH = Path(__file__).resolve().parents[2] / "deploy/harbor/ebs_lifecycle.py"
SPEC = importlib.util.spec_from_file_location("ebs_lifecycle", MODULE_PATH)
lifecycle = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lifecycle)


class Provider:
    def __init__(self):
        self.events = []
        self.owner = "alpha"
        self.workers = {"alpha": "running", "beta": "stopped"}
        self.block_stop = False
        self.multiattach = False
        self.clock = 0
        self.fail_after = None
        self.project = "library"

    def pause(self, delay):
        self.clock += delay

    def call(self, name, args, _remaining):
        worker = args[args.index("--instance-id") + 1] if "--instance-id" in args else args[-1]
        tags = [{"Key": "emda:project", "Value": self.project}]
        if name == "describe-volumes":
            attachment = {"InstanceId": self.owner, "Device": "/dev/sdf",
                          "DeleteOnTermination": False, "State": "attached"}
            return {"Volumes": [{"VolumeId": "volume", "AvailabilityZone": "zone", "Tags": tags,
                                 "MultiAttachEnabled": self.multiattach, "Encrypted": True,
                                 "VolumeType": "gp3", "Size": 5,
                                 "State": "in-use" if self.owner else "available",
                                 "Attachments": [attachment] if self.owner else []}]}
        if name == "describe-instances":
            return {"Reservations": [{"Instances": [
                {"InstanceId": worker, "Placement": {"AvailabilityZone": "zone"},
                 "Tags": tags, "RootDeviceType": "ebs", "RootDeviceName": "/dev/sda1",
                 "PrivateIpAddress": "127.0.0.1", "State": {"Name": self.workers[worker]}}
            ]}]}
        self.events.append((name, worker))
        if name == "stop-instances":
            self.workers[worker] = "stopping" if self.block_stop else "stopped"
        elif name == "detach-volume":
            assert "--force" not in args
            assert self.workers[worker] == "stopped" and self.owner == worker
            self.owner = None
        elif name == "attach-volume":
            assert self.owner is None and self.workers[worker] == "stopped"
            self.owner = worker
        elif name == "start-instances":
            assert self.owner == worker
            self.workers[worker] = "running"
        else:
            raise AssertionError(name)
        if name == self.fail_after:
            self.fail_after = None
            raise lifecycle.LifecycleError("Lost provider response")


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.provider = Provider()
        self.project = lifecycle.EbsProject(
            {"project": "library", "volume": "volume", "workers": ["alpha", "beta"],
             "zone": "zone", "timeout_seconds": 10, "max_volume_gib": 5},
            self.provider.call, lambda: self.provider.clock, self.provider.pause,
        )

    def test_sleep_wake_and_move_use_exclusive_attachment(self):
        self.assertEqual(self.project.operate("sleep")["instance_state"], "stopped")
        self.assertEqual(self.project.operate("wake", "alpha")["instance_state"], "running")
        with self.assertRaises(lifecycle.LifecycleError):
            self.project.operate("wake", "beta")
        self.assertEqual(self.project.operate("move", "beta")["owner"], "beta")
        self.assertEqual(self.provider.events, [
            ("stop-instances", "alpha"), ("start-instances", "alpha"),
            ("stop-instances", "alpha"), ("detach-volume", "alpha"),
            ("attach-volume", "beta"), ("start-instances", "beta"),
        ])
        self.assertEqual(self.project.operate("status"), {
            "owner": "beta", "attachment": "attached", "instance_state": "running",
        })

    def test_unconfirmed_fence_keeps_replacement_off(self):
        self.provider.block_stop = True
        with self.assertRaises(lifecycle.LifecycleError):
            self.project.operate("move", "beta")
        self.assertEqual(self.provider.owner, "alpha")
        self.assertEqual(self.provider.workers["beta"], "stopped")
        self.assertEqual(self.provider.events, [("stop-instances", "alpha")])

    def test_lost_response_reconciles_on_retry_at_each_transition(self):
        for action in ("stop-instances", "detach-volume", "attach-volume", "start-instances"):
            with self.subTest(action=action):
                self.setUp()
                self.provider.fail_after = action
                with self.assertRaises(lifecycle.LifecycleError):
                    self.project.operate("move", "beta")
                self.assertEqual(self.project.operate("move", "beta")["owner"], "beta")
                self.assertEqual(len(self.provider.events), 4)
                self.assertEqual(self.provider.workers["alpha"], "stopped")

    def test_invalid_volume_and_busy_lock_block_work(self):
        self.provider.multiattach = True
        with self.assertRaises(lifecycle.LifecycleError):
            self.project.operate("move", "beta")
        self.assertFalse(self.provider.events)
        self.provider.multiattach = False
        self.provider.project = "other-project"
        with self.assertRaises(lifecycle.LifecycleError):
            self.project.operate("sleep")
        self.assertFalse(self.provider.events)
        with tempfile.TemporaryDirectory() as directory:
            with lifecycle.lock_volume(Path(directory), "volume"):
                with self.assertRaises(lifecycle.LifecycleError):
                    with lifecycle.lock_volume(Path(directory), "volume"):
                        self.fail("second operation acquired the project lock")
            with lifecycle.lock_volume(Path(directory), "volume"):
                pass
