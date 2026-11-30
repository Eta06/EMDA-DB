import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmarks.services import LocalService, docker_logs
from benchmarks.kv_matrix import load_verified_prefix, summary, validate


class ReopenPhaseTests(unittest.TestCase):
    def test_phases_preserve_combined_time_and_legacy_results(self):
        result = {"engine": "emda", "clients": 1, "requests_per_client": 1,
                  "keys_per_request": 1, "verified_after_reopen": 1,
                  "wall_ns": 100, "samples_ns": [[90]], "reopen_verify_ns": 3000000}
        case = {"workload": "single", "clients": 1, "round": 1, "variant": "emda",
                "result": result, "process": {"cpu_seconds": .01}}
        validate(result, "emda", 1, 1, 1, False, {})
        self.assertNotIn("median_reopen_ms", next(summary([case])))
        result["reopen_ns"] = 2000000
        with self.assertRaisesRegex(ValueError, "phase times"):
            validate(result, "emda", 1, 1, 1, False, {})
        result["verify_ns"] = 2000001
        with self.assertRaisesRegex(ValueError, "phase times"):
            validate(result, "emda", 1, 1, 1, False, {})
        result["verify_ns"] = 1000000
        validate(result, "emda", 1, 1, 1, False, {})
        item = next(summary([case]))
        self.assertEqual(item["median_reopen_ms"], 2)
        self.assertEqual(item["median_verify_ms"], 1)
        self.assertEqual(item["median_reopen_verify_ms"], 3)


class DisposableServiceDiagnosticsTests(unittest.TestCase):
    def service(self):
        service = LocalService.__new__(LocalService)
        service.backend = "mongo"
        service.name = "disposable-test"
        service.env = {"EMDA_BENCH_PG_PASSWORD": "test-secret"}
        return service

    @patch("benchmarks.services.subprocess.run")
    def test_logs_are_bounded_and_use_local_docker(self, run):
        run.return_value = Mock(stdout="x" * 9000)
        self.assertEqual(len(docker_logs("disposable-test")), 8192)
        args, kwargs = run.call_args
        self.assertEqual(args[0][:3], ["docker", "--host=unix:///var/run/docker.sock", "logs"])
        self.assertNotIn("DOCKER_HOST", kwargs["env"])

    @patch("benchmarks.services.docker_logs", return_value="diagnostic test-secret")
    def test_state_and_logs_redact_password(self, _logs):
        diagnostic = self.service().startup_diagnostics({"Error": "test-secret", "ExitCode": 123})
        self.assertNotIn("test-secret", diagnostic)
        self.assertEqual(diagnostic.count("<redacted>"), 2)
        self.assertIn("123", diagnostic)

    @patch("benchmarks.services.time.sleep")
    @patch("benchmarks.services.docker_logs", return_value="diagnostic")
    @patch("benchmarks.services.docker")
    def test_exited_container_is_reported_without_waiting_for_timeout(self, docker, _logs, sleep):
        def command(*args, **_kwargs):
            if args[0] == "port":
                return "127.0.0.1:1234"
            if args[0] == "inspect":
                return json.dumps([{"State": {"Running": False, "Status": "exited", "ExitCode": 132}}])
            return ""

        docker.side_effect = command
        service = self.service()
        service.ready = Mock(side_effect=ConnectionError("not ready test-secret"))
        with self.assertRaisesRegex(RuntimeError, "ExitCode.*132") as error:
            service.start()
        self.assertNotIn("test-secret", str(error.exception))
        self.assertIsNone(error.exception.__cause__)
        sleep.assert_not_called()

    @patch("benchmarks.services.time.monotonic", side_effect=[0, 61])
    @patch("benchmarks.services.docker_logs", return_value="running")
    @patch("benchmarks.services.docker")
    def test_timeout_still_reports_state(self, docker, _logs, _monotonic):
        docker.side_effect = lambda *args, **_kwargs: (
            "127.0.0.1:1234" if args[0] == "port" else
            json.dumps([{"State": {"Running": True}}]) if args[0] == "inspect" else ""
        )
        with self.assertRaisesRegex(RuntimeError, "did not become ready.*Running.*True"):
            self.service().start()

    @patch("benchmarks.services.docker")
    def test_explicit_memory_limit_is_applied_and_reported(self, docker):
        def command(*args, **_kwargs):
            if args[0] == "image":
                return json.dumps([{"Id": "test-image"}])
            if args[0] == "inspect":
                return json.dumps([{"HostConfig": {"Memory": 8 << 30, "CpusetCpus": "2-3"}}])
            return ""

        docker.side_effect = command
        with tempfile.TemporaryDirectory() as directory:
            fixture = LocalService("redis", directory, "2-3", memory_limit_bytes=8 << 30)
            try:
                create = next(call.args for call in docker.call_args_list if call.args[0] == "create")
                self.assertEqual(create[create.index("--memory") + 1], str(8 << 30))
                self.assertEqual(fixture.metadata()["memory_limit_bytes"], 8 << 30)
            finally:
                fixture.close()

    def test_redis_memory_change_can_resume_only_before_successful_redis_case(self):
        order = [["single", 1, 1, engine] for engine in ("emda", "redis")]
        report = {"case_order": order, "versions": {"redis": "8.12.0"},
                  "redis_memory_mib": 8192, "sqlite_busy_timeout_seconds": None}
        # Older manifests omitted the field and used a fixed 2 GiB cap.
        previous = {key: value for key, value in report.items() if key != "redis_memory_mib"}
        def case(engine):
            result = {"engine": engine, "clients": 1, "requests_per_client": 1,
                      "keys_per_request": 1, "verified_after_reopen": 1,
                      "wall_ns": 20, "samples_ns": [[10]], "engine_version": "8.12.0"}
            if engine == "redis":
                result["service"] = {"memory_limit_bytes": 2 << 30}
            return {"workload": "single", "clients": 1, "round": 1, "variant": engine,
                    "result": result, "process": {"cpu_seconds": .01}}

        dimensions = {"single": (1, 1)}
        engines = {"emda": ("emda", None), "redis": ("redis", None)}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "prefix.json"
            previous["cases"] = [case("emda")]
            path.write_text(json.dumps(previous))
            self.assertEqual(load_verified_prefix(path, report, dimensions, engines), previous["cases"])

            previous["cases"].append(case("redis"))
            path.write_text(json.dumps(previous))
            with self.assertRaisesRegex(ValueError, "fixture settings differ"):
                load_verified_prefix(path, report, dimensions, engines)
            self.assertEqual(load_verified_prefix(path, report | {"redis_memory_mib": 2048},
                                                  dimensions, engines), previous["cases"])


if __name__ == "__main__":
    unittest.main()
