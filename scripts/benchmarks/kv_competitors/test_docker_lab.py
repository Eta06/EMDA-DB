"""Offline checks for the disposable Docker benchmark runner."""
from contextlib import redirect_stderr
import hashlib
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import call, patch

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
            self.assertNotIn("startup_idle", record)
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

    def test_idle_oom_invalidates_trial_and_removes_container(self):
        clean = {**CLEAN, "cpu.stat": "usage_usec 100", "memory.current": "200"}
        for events in ("oom 1\noom_kill 0", "oom 0\noom_kill 1"):
            with self.subTest(events=events), patch.object(lab, "docker", return_value="cid") as docker, \
                    patch.object(lab, "read_group", side_effect=[clean, {**clean, "memory.events": events}]), \
                    patch.object(lab.time, "sleep"), self.assertRaisesRegex(RuntimeError, "OOM"):
                lab.startup_idle(options("redis", "--resource-samples", "1"), "redis",
                                 [], ["image"], ["--rm"], [], {}, 6379, Path("."))
            self.assertEqual(docker.call_args_list[-1], call("rm", "-fv", "cid"))

    def test_repeatable_startup_and_idle_sampling(self):
        args = options("redis", "--resource-samples", "2", "--idle-seconds", "2.5")
        result = json.dumps({"client_after": CLEAN})
        responses = ["main", "", "image", "", result, "",
                     "first", "", "", "", "", "second", "", "", "", ""]
        resources = [
            {"cpu.stat": "usage_usec 1000", "memory.current": "100"},
            {"cpu.stat": "usage_usec 1500", "memory.current": "120"},
            {"cpu.stat": "usage_usec 2000", "memory.current": "200"},
            {"cpu.stat": "usage_usec 2300", "memory.current": "190"},
        ]
        times = [0, 10_000, 30_000, 40_000, 50_000,
                 100_000, 130_000, 180_000, 200_000, 260_000]
        with patch.object(lab, "docker", side_effect=responses) as docker, \
                patch.object(lab, "sample", side_effect=[CLEAN, CLEAN]), \
                patch.object(lab, "resource_sample", side_effect=resources), \
                patch.object(lab.time, "monotonic_ns", side_effect=times), \
                patch.object(lab.time, "sleep") as sleep:
            record = lab.run(args, "redis", Path("."))
        self.assertEqual(docker.call_args_list[5].args, ("rm", "-fv", "main"))
        self.assertEqual(docker.call_args_list[6].args[:2], ("create", "--network=none"))
        queries = [item for item in docker.call_args_list if lab.FIRST_QUERY in item.args]
        self.assertEqual(len(queries), 2)
        self.assertTrue(all(item.args[item.args.index("--engine") + 1] == "redis" for item in queries))
        sleep.assert_has_calls([call(2.5), call(2.5)])
        self.assertEqual(record["startup_idle"], {
            "status": "ok", "initial_storage": "fresh", "requested_samples": 2, "requested_idle_seconds": 2.5,
            "samples": [
                {"process_ready_ns": 10_000, "first_query_ns": 30_000,
                 "idle": {"duration_ns": 10_000, "cpu_usage_delta_usec": 500,
                          "memory_current_before_bytes": 100, "memory_current_after_bytes": 120}},
                {"process_ready_ns": 30_000, "first_query_ns": 80_000,
                 "idle": {"duration_ns": 60_000, "cpu_usage_delta_usec": 300,
                          "memory_current_before_bytes": 200, "memory_current_after_bytes": 190}},
            ],
        })
        docker.assert_any_call("rm", "-fv", "first")
        docker.assert_any_call("rm", "-fv", "second")

    def test_first_query_uses_profile_adapter_with_shared_timing_boundaries(self):
        before = {"cpu.stat": "usage_usec 10", "memory.current": "100"}
        after = {"cpu.stat": "usage_usec 15", "memory.current": "105"}
        for name, engine in (("ordinary", "emda"), ("economy", "emda"),
                             ("postgres", "postgres"), ("mongodb", "mongodb")):
            def start(*cmd, **kwargs):
                if cmd[0] == "create" and engine == "emda":
                    self.assertIn(f"{tmp}/startup-0:/lab/projects", cmd)
                    log = Path(tmp) / "startup-0/kvbench-disposable-test/data/records.log"
                    log.parent.mkdir(parents=True)
                    log.touch()
                return "cid"

            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(lab, "docker", side_effect=start) as docker, \
                    patch.object(lab, "resource_sample", side_effect=[before, after]), \
                    patch.object(lab.time, "monotonic_ns", side_effect=[0, 20, 50, 60, 90]), \
                    patch.object(lab.time, "sleep") as sleep:
                result = lab.startup_idle(options(name, "--resource-samples", "1", "--idle-seconds", "0.25"),
                                          name, ["--cpus=2"], ["image"], ["--rm"], ["--host", "127.0.0.1"], {}, 1234, Path(tmp))
            query = next(item for item in docker.call_args_list if lab.FIRST_QUERY in item.args)
            self.assertEqual(query.args[query.args.index("--engine") + 1], engine)
            self.assertEqual(result["samples"][0]["process_ready_ns"], 20)
            self.assertEqual(result["samples"][0]["first_query_ns"], 50)
            self.assertEqual(result["samples"][0]["idle"]["duration_ns"], 30)
            sleep.assert_called_once_with(0.25)

    def test_emda_samples_initialize_distinct_empty_project_roots(self):
        stats = {"cpu.stat": "usage_usec 10", "memory.current": "100"}
        for name in ("ordinary", "economy"):
            roots = []

            def docker(*cmd, **kwargs):
                if cmd[0] == "create":
                    mount, = [part for part in cmd if part.endswith(":/lab/projects")]
                    root = Path(mount.split(":")[0])
                    self.assertEqual(root, Path(tmp) / f"startup-{len(roots)}")
                    self.assertEqual(list(root.iterdir()), [])
                    roots.append(root)
                    log = root / "kvbench-disposable-test/data/records.log"
                    log.parent.mkdir(parents=True)
                    log.touch()
                return "cid"

            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(lab, "docker", side_effect=docker), \
                    patch.object(lab, "resource_sample", return_value=stats), patch.object(lab.time, "sleep"):
                result = lab.startup_idle(options(name, "--resource-samples", "2"), name,
                                          [], ["image"], [], [], {}, 7443, Path(tmp))
                self.assertEqual(result["initial_storage"], "fresh")
                self.assertEqual(len(roots), 2)

    def test_fresh_startup_refuses_reused_or_unmounted_storage(self):
        stats = {"cpu.stat": "usage_usec 10", "memory.current": "100"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(lab, "docker", return_value="cid") as docker, \
                patch.object(lab, "resource_sample", return_value=stats), patch.object(lab.time, "sleep"):
            folder = Path(tmp)
            original = folder / "projects/kvbench-disposable-test/data/records.log"
            original.parent.mkdir(parents=True)
            original.write_bytes(b"old")

            def sample():
                lab.startup_idle(options("ordinary", "--resource-samples", "1"), "ordinary",
                                 [], ["image"], [], [], {}, 7443, folder)

            with self.assertRaisesRegex(RuntimeError, "initialize fresh storage"):
                sample()
            docker.assert_called_with("rm", "-fv", "cid")
            docker.reset_mock()
            with self.assertRaises(FileExistsError):
                sample()
            docker.assert_not_called()
            self.assertEqual(original.read_bytes(), b"old")

    def test_sqlite_has_no_standalone_idle_service(self):
        with patch.object(lab, "docker", return_value=json.dumps({"client_after": CLEAN})) as docker, \
                patch.object(lab, "resource_sample") as resource_sample, \
                patch.object(lab.time, "monotonic_ns") as monotonic, \
                patch.object(lab.time, "sleep") as sleep:
            record = lab.run(options("sqlite", "--resource-samples", "3"), "sqlite", Path("."))
        self.assertEqual(record["startup_idle"], {
            "status": "not_applicable", "requested_samples": 3, "requested_idle_seconds": 10.0,
            "reason": "embedded SQLite has no standalone server process or idle service", "samples": [],
        })
        docker.assert_called_once()
        resource_sample.assert_not_called()
        monotonic.assert_not_called()
        sleep.assert_not_called()

    def test_resource_sampling_options_are_validated(self):
        for flags in (["--resource-samples", "-1"], ["--idle-seconds", "0"], ["--idle-seconds", "-1"],
                      ["--idle-seconds", "nan"], ["--idle-seconds", "inf"]):
            with self.subTest(flags=flags), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                options("redis", *flags)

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
