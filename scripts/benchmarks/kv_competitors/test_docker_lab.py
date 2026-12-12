"""Offline checks for the disposable Docker benchmark runner."""
from contextlib import redirect_stderr
import hashlib
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts.benchmarks.kv_competitors import docker_lab as lab


CLEAN = {"memory.events": "oom 0\noom_kill 0"}


def options(name, *flags):
    return lab.parse_args([name, "--binary", __file__, "--drivers", ".", *flags])


class DockerLabTest(unittest.TestCase):
    def test_sqlite_combined_allowance_is_explicit(self):
        for flags, scale in (([], 1), (["--equal-total"], 2)):
            with patch.object(lab, "docker", return_value=json.dumps({"client_after": CLEAN})) as docker:
                record = lab.run(options("sqlite", *flags), "sqlite", Path("."))
            self.assertEqual(record["budget"], "equal-total" if flags else "per-container")
            self.assertEqual(record["container_limits"], [
                f"--cpus={2 * scale}", f"--memory={512 * scale}m", f"--memory-swap={512 * scale}m"])
            docker.assert_called_once()
            self.assertEqual(list(docker.call_args.args[2:5]), record["container_limits"])

    def test_project_caps_and_workload(self):
        for name in ("ordinary", "economy"):
            for large in (False, True):
                with self.subTest(name=name, large=large), tempfile.TemporaryDirectory() as tmp:
                    args = options(name, "--clients", "8", "--preload", "25000",
                                   "--ops", "16000", "--value-bytes", "1024",
                                   *(["--large-fixture", "--emda-runtime", "python"] if large else []))
                    result = json.dumps({"client_after": CLEAN})
                    responses = ["emda-server 0.8.0", "cid", "", "image", "", result, ""]
                    with patch.object(lab.subprocess, "run"), patch.object(lab, "sample", return_value=CLEAN), \
                            patch.object(lab, "docker", side_effect=responses) as docker:
                        report = lab.run(args, name, Path(tmp))
                    project = json.loads((Path(tmp) / "config").read_text())["projects"][0]
                    caps = dict(max_in_flight=32, sql_log_bytes=1 << 20,
                                max_live_keys_per_store=1_000_000 if large else 100_000,
                                data_log_bytes=1 << 30 if large else 128 << 20)
                    if name == "economy":
                        caps["economy_data_bytes"] = 3 << 30 if large else 256 << 20
                    if name == "ordinary" and large:
                        caps["max_live_key_bytes_per_store"] = 16 << 20
                    self.assertEqual(report["project_caps"], caps)
                    self.assertEqual({k: v for k, v in project.items() if k not in ("id", "credentials")}, caps)
                    self.assertEqual(report["sha256"], hashlib.sha256(args.binary.read_bytes()).hexdigest())
                    runtime = lab.PY if large else lab.DEB
                    probe, server = [call.args for call in docker.call_args_list[:2]]
                    self.assertEqual(probe[:3], ("run", "--rm", "--network=none"))
                    self.assertEqual(probe[-3:], (runtime, "/server", "--version"))
                    self.assertEqual(server[-3:], (runtime, "/server", "/lab/config"))
                    self.assertEqual(report["server_runtime_image"], runtime)
                    self.assertEqual(report["server_version"], "emda-server 0.8.0")
                    self.assertEqual(report["server_image"], "image")
                    client = docker.call_args_list[5].args
                    self.assertEqual("--preload-timeout-seconds" in client, large)
                    if large:
                        self.assertEqual(client[client.index("--preload-timeout-seconds") + 1], "1200")
                    for command in (probe, server, client):
                        for limit in ("--cpus=2", "--memory=512m", "--memory-swap=512m"):
                            self.assertIn(limit, command)
                    for flag, value in (("--clients", "8"), ("--preload-keys-per-client", "25000"),
                                        ("--ops-per-client", "16000"), ("--value-bytes", "1024")):
                        self.assertEqual(client[client.index(flag) + 1], value)

    def test_incompatible_runtime_fails_before_fixture_creation(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            options("ordinary", "--emda-runtime", "custom:latest")
        args = options("economy", "--emda-runtime", "python")
        for result in (subprocess.CalledProcessError(1, "docker"), "unknown"):
            with patch.object(lab, "docker", side_effect=[result]) as docker, \
                    patch.object(lab, "setup_emda") as setup:
                with self.assertRaisesRegex(RuntimeError, "--version"):
                    lab.run(args, "economy", Path("."))
                docker.assert_called_once()
                setup.assert_not_called()

    def test_rejects_worker_and_client_oom(self):
        for role in ("worker", "client"):
            for events in ("oom 1\noom_kill 0", "oom 0\noom_kill 1"):
                bad = {"memory.events": events}
                result = json.dumps({"client_after": bad if role == "client" else CLEAN})
                with self.subTest(role=role, events=events), \
                        patch.object(lab, "sample", side_effect=[CLEAN, bad if role == "worker" else CLEAN]), \
                        patch.object(lab, "docker", side_effect=["cid", "", "image", "", result, ""]) as docker:
                    with self.assertRaisesRegex(RuntimeError, role):
                        lab.run(options("redis"), "redis", Path("."))
                    docker.assert_called_with("rm", "-fv", "cid")

    def test_removes_anonymous_volumes_even_on_start_failure(self):
        for name in ("redis", "postgres", "mongodb"):
            with self.subTest(name=name), patch.object(lab, "docker", side_effect=[
                    "cid", RuntimeError("start failed"), ""]) as docker:
                with self.assertRaisesRegex(RuntimeError, "start failed"):
                    lab.run(options(name), name, Path("."))
                self.assertEqual(docker.call_args_list[0].args[0], "create")
                self.assertEqual(docker.call_args_list[1].args, ("start", "cid"))
                docker.assert_called_with("rm", "-fv", "cid")
