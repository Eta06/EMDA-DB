from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import random
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.benchmarks.kv_competitors import docker_lab

from scripts.benchmarks.kv_competitors.soak import atomic_probe, operation, parse_args, require_restart, run, summary


class SoakTest(unittest.TestCase):
    def test_atomic_probe_checks_every_revision_without_retry(self):
        admin = Mock()
        state = {}
        admin.kv_put_many.side_effect = state.update
        admin.kv_get_many.side_effect = lambda keys: [state.get(k) for k in keys]
        first = atomic_probe(admin, 1, write=True)
        self.assertEqual(len(state), 64)
        self.assertTrue(all(len(v) == 1024 for v in state.values()))
        self.assertEqual(first, atomic_probe(admin, 1))
        stale = state["probe/63"]
        self.assertNotEqual(first, atomic_probe(admin, 2, write=True))
        state["probe/63"] = stale
        with self.assertRaisesRegex(RuntimeError, "atomic probe mismatch"):
            atomic_probe(admin, 2)
        self.assertEqual(admin.kv_put_many.call_count, 2)
        admin.kv_put_many.side_effect = ConnectionResetError
        with self.assertRaises(ConnectionResetError):
            atomic_probe(admin, 3, write=True)
        self.assertEqual(admin.kv_put_many.call_count, 3)

    def test_restart_needs_full_model_proof(self):
        proof = dict(verified=24, model_sha256="a" * 64, missing=dict(kv=1, document=0, sql=2))
        for bad in ({}, {"verified": 24}, dict(proof, verified=23), dict(proof, model_sha256="b" * 64)):
            with self.subTest(bad=bad), self.assertRaises((ValueError, RuntimeError)):
                require_restart(dict(keys=8, load=dict(result=proof), restart=dict(result=bad)))

    def test_refuse_ram_backed_storage_before_launch(self):
        with patch.object(docker_lab.subprocess, "check_output") as stat:
            for kind in ("tmpfs", "ramfs"):
                stat.return_value = kind + "\n"
                with self.assertRaisesRegex(RuntimeError, "TMPDIR"):
                    docker_lab.disk_scratch()
            stat.return_value = "ext2/ext3\n"
            with docker_lab.disk_scratch() as scratch:
                self.assertTrue(docker_lab.Path(scratch).is_dir())
            self.assertFalse(docker_lab.Path(scratch).exists())

    def test_server_runtime_for_load_and_restart(self):
        args = parse_args([__file__, "economy", "--emda-runtime", "python"])
        verification = json.dumps(dict(verified=3 * args.keys, model_sha256="a" * 64,
                                       missing=dict(kv=1, document=0, sql=2)))
        responses = ["emda-server 0.8.0"] + ["cid", verification, "", "0", ""] * 2
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as output, \
                patch.object(docker_lab.subprocess, "run"), \
                patch.object(docker_lab, "sample", return_value={"memory.events": "oom 0\noom_kill 0"}), \
                patch.object(docker_lab, "docker", side_effect=responses) as docker:
            run(args, Path(tmp))
        report = json.loads(output.getvalue())
        self.assertEqual(report["server_runtime"], "python")
        self.assertEqual(report["server_runtime_image"], docker_lab.PY)
        self.assertEqual(report["server_version"], "emda-server 0.8.0")
        self.assertEqual(docker.call_args_list[0].args[-3:], (docker_lab.PY, "/server", "--version"))
        for index in (1, 6):
            server = docker.call_args_list[index].args
            self.assertEqual(server[-3:], (docker_lab.PY, "/server", "/lab/config"))
            self.assertIn("--memory=64m", server)
            self.assertIn("MALLOC_ARENA_MAX=2", server)

    def test_container_limits(self):
        defaults = parse_args(["server", "economy"])
        self.assertEqual((defaults.memory_mib, defaults.arenas), (64, None))
        self.assertEqual(defaults.emda_runtime, "debian")
        ordinary = parse_args(["server", "ordinary", "--memory-mib", "512", "--arenas", "2"])
        self.assertEqual((ordinary.memory_mib, ordinary.arenas), (512, 2))
        for flags in (["economy", "--arenas", "1"], ["ordinary", "--arenas", "0"],
                      ["ordinary", "--memory-mib", "0"], ["ordinary", "--emda-runtime", "latest"]):
            with self.subTest(flags=flags), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                parse_args(["server", *flags])

    def test_admission_wait_is_an_economy_server_option(self):
        flag = "--admission-wait-ms"
        self.assertIsNone(parse_args(["server", "economy"]).admission_wait_ms)
        for value in (1, 500):
            args = parse_args(["server", "economy", flag, str(value)])
            self.assertEqual(args.admission_wait_ms, value)
        for binary, profile, value in (("server", "ordinary", 50), ("client", "economy", 50),
                                       ("server", "economy", 0), ("server", "economy", 501)):
            with self.subTest(binary=binary, profile=profile, value=value), \
                    redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                parse_args([binary, profile, flag, str(value)])

    def test_bounds_and_percentiles(self):
        for flag, value in [("--keys", 1), ("--keys", 16385), ("--cycles", 0), ("--interval", 61)]:
            with self.subTest(flag=flag), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                parse_args(["server", "ordinary", flag, str(value)])
        self.assertEqual(summary(Counter(range(100, 0, -1))),
                         {"count": 100, "p50_us": 50, "p99_us": 99, "max_us": 100})

    def test_exact_latency_ranks_with_ties_and_long_tails(self):
        rng = random.Random(78)
        with self.assertRaisesRegex(RuntimeError, "no latency samples"):
            summary({})
        for n in (1, 2, 3, 98, 99, 100, 101, 199, 200, 201, 10001):
            for values in ([0] * n, list(range(n)), [rng.randrange(8) for _ in range(n)]):
                values[-1] = 15_000_001
                rng.shuffle(values)
                ordered = sorted(values)
                self.assertEqual(summary(Counter(values)), {
                    "count": n, "p50_us": ordered[(50 * n - 1) // 100],
                    "p99_us": ordered[(99 * n - 1) // 100], "max_us": ordered[-1],
                })
        self.assertEqual(summary({0: 99_000_000, 20_000_000: 1_000_000}),
                         dict(count=100_000_000, p50_us=0, p99_us=0, max_us=20_000_000))

    def test_oracle_checks_deletes_and_distinguishes_integers_from_booleans(self):
        client = Mock()
        client.document_get.return_value = {"rev": True}
        client.sql_read.return_value = {"rows": [[True]]}
        client.kv_get.return_value = b"01"
        for kind in ("kv", "sql", "document"):
            for expected in (None, 1):
                with self.subTest(kind=kind), self.assertRaises(RuntimeError):
                    operation(client, kind, 5, None, expected, "read")
        client.document_delete.return_value = False
        with self.assertRaises(RuntimeError):
            operation(client, "document", 5, 3, 2, "delete")

    def test_single_row_acknowledgements(self):
        client = Mock()
        for action, status in [("insert", "inserted"), ("update", "updated"), ("delete", "deleted")]:
            for rows in (0, 2, True):
                client.sql.return_value = {"status": status, "rows": rows}
                with self.assertRaises(RuntimeError):
                    operation(client, "sql", 5, 10, 9, action)
            client.sql.return_value = {"status": status, "rows": 1}
            self.assertEqual(operation(client, "sql", 5, 10, 9, action), None if action == "delete" else 10)
