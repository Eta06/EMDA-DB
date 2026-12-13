"""Offline tests. Set PROBE_BINARY and PROBE_SDK to add the end-to-end trials."""
from collections import Counter
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import gather_mixed as g

BINARY, SDK = os.environ.get("PROBE_BINARY"), os.environ.get("PROBE_SDK")


def spec(pattern="steady", clients=4, ops=800, **kw):
    return dict(dict(ops=g.lane_ops(ops, clients, pattern), pool=16, value_bytes=64, pattern=pattern, burst=15,
                     gap_ms=1, seed=1, cgroup=None), **kw)


class FakeStore:
    """An in-memory session; corrupt=(key) returns a stale or wrong answer for one key."""
    def __init__(self, data, lose=None):
        self.data, self.lose = dict(data), lose
    kv_get = lambda self, key: self.data.get(key)
    def kv_put(self, key, value):
        if key != self.lose:
            self.data[key] = value
    def kv_delete(self, key):
        if key != self.lose:
            del self.data[key]


class Plan(unittest.TestCase):
    def test_mix_is_exact_deterministic_and_kinds_use_separate_keys(self):
        for pattern in ("steady", "burst", "depart"):
            s = spec(pattern)
            for lane, n in enumerate(s["ops"]):
                jobs, state = g.plan(lane, s)
                self.assertEqual((jobs, state), g.plan(lane, s))
                count = Counter(k for k, _, _ in jobs)
                self.assertEqual([count[k] / n for k in g.KINDS], [.4, .2, .2, .2])
                groups = {k: {key.split("/")[1] for kind, key, _ in jobs if kind == k} for k in g.KINDS}
                self.assertEqual([groups[k] for k in g.KINDS[1:]], [{"i"}, {"o"}, {"d"}])
                for kind in ("insert", "delete"):
                    keys = [key for k, key, _ in jobs if k == kind]
                    self.assertEqual(len(keys), len(set(keys)))
                self.assertTrue(all(key.startswith(f"{lane:03}/") for _, key, _ in jobs))
                reads = [v is None for k, _, v in jobs if k == "get"]
                self.assertTrue(any(reads) and not all(reads))
        self.assertNotEqual(g.plan(0, spec())[0], g.plan(0, spec(seed=2))[0])

    def test_lane_shares(self):
        self.assertEqual(g.lane_ops(800, 4, "steady"), [200] * 4)
        self.assertEqual(g.lane_ops(800, 4, "depart"), [80, 160, 240, 320])
        self.assertEqual(g.lane_ops(1, 2, "burst"), [10, 10])

    def test_replay_reaches_the_planned_state_and_detects_each_lost_write(self):
        s = spec(clients=1, ops=400)
        jobs, state = g.plan(0, s)
        store, times = FakeStore(g.seeds(0, s)), {k: [] for k in g.KINDS}
        g.run_jobs(store, jobs, times)
        self.assertEqual(store.data, {k: v for k, v in state.items() if v is not None})
        self.assertEqual([len(times[k]) for k in g.KINDS], [160, 80, 80, 80])
        for kind in g.KINDS[1:]:
            written, lost = set(), None
            for k, key, _ in jobs:  # a key read back after its write of this kind
                if k == kind:
                    written.add(key)
                elif k == "get" and key in written:
                    lost = key
                    break
            with self.assertRaisesRegex(RuntimeError, "MISMATCH during load: " + lost):
                g.run_jobs(FakeStore(g.seeds(0, s), lost), jobs, {k: [] for k in g.KINDS})


class Measure(unittest.TestCase):
    def test_percentiles_and_burst_pauses(self):
        self.assertEqual(g.latency(range(1000, 101_000, 1000)),
                         dict(n=100, p50_us=50, p95_us=95, p99_us=99, max_us=100))
        times = {k: [1000, 2000] for k in g.KINDS}
        rows = [([(0, 10), (100, 120)], times, {}, {}), ([(5, 20), (101, 110)], times, {}, {})]
        out = g.summarize(rows, dict(cgroup=None))
        self.assertAlmostEqual(out["active_s"] * 1e9, 40)
        self.assertAlmostEqual(out["wall_s"] * 1e9, 120)
        self.assertEqual((out["ops"], out["writes"], out["reads_verified"]), (16, 12, 4))

    def test_cgroup_window_spans_first_to_last_lane(self):
        with tempfile.TemporaryDirectory() as tmp:
            def shot(cpu, memory):
                for name, text in {"cpu.stat": f"usage_usec {cpu}\nthrottled_usec {cpu // 10}\n",
                                   "memory.current": f"{memory}\n", "memory.stat": "anon 7\nfile 8\npgfault 9\n",
                                   "memory.events": "oom_kill 0\n"}.items():
                    (Path(tmp) / name).write_text(text)
                return g.cgroup_snapshot(Path(tmp))
            rows = [(None, None, shot(110, 1), shot(900, 2)), (None, None, shot(100, 3), shot(1100, 4))]
        out = g.resources(rows, 100)
        self.assertEqual(out, dict(cpu=dict(usage_usec=1000, throttled_usec=100), cpu_us_per_op=10,
                                   memory_start=3, memory_end=4, memory_stat_end=dict(anon=7, file=8)))

    def test_counters_must_match_the_arm_and_writes(self):
        good = dict(profile="ordinary", enabled=True, rounds=5, records=9, waits=1)
        self.assertEqual(g.check_stats("ordinary", 1, 4, 9, dict(GATHER_STATS=good)), 5)
        for arm, clients, writes in ((0, 4, 9), (1, 1, 9), (1, 4, 10)):
            with self.assertRaises(RuntimeError):
                g.check_stats("ordinary", arm, clients, writes, dict(GATHER_STATS=good))


@unittest.skipUnless(BINARY and SDK, "PROBE_BINARY and PROBE_SDK are not set")
class EndToEnd(unittest.TestCase):
    def run_driver(self, *args):
        with tempfile.TemporaryDirectory() as work, contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            g.main(["--binary", BINARY, "--sdk", SDK, "--work", work, "--cycles", "1", "--ops", "200", *args])
            self.assertEqual(os.listdir(work), [])
        return [json.loads(line) for line in out.getvalue().splitlines()], err.getvalue()

    def check(self, rows):
        self.assertEqual([r["arm"] for r in rows], [0, 1, 1, 0])
        for r in rows:
            self.assertEqual((r["ops"], r["writes"], r["reads_verified"]), (200, 120, 80))
            self.assertEqual((r["final_live"], r["final_absent"]), (4 * 64 + 40, 40))

    def test_docker_path_with_a_stand_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            fake = Path(__file__).with_name("fake_docker.py").resolve()
            (root / "bin/docker").write_text(f'#!/bin/sh\nexec "{sys.executable}" -B "{fake}" "$@"\n')
            (root / "bin/docker").chmod(0o700)
            env = dict(FAKE_DOCKER=tmp, PATH=f"{root / 'bin'}:{os.environ['PATH']}")
            with mock.patch.dict(os.environ, env), mock.patch.object(g, "PROC", root / "proc"), \
                    mock.patch.object(g, "CGROUP", root / "cgroup"):
                rows, text = self.run_driver("--profiles", "economy", "--pattern", "depart")
                with mock.patch.dict(os.environ, FAKE_OOM="1"), self.assertRaisesRegex(RuntimeError, "out of memory"):
                    self.run_driver("--profiles", "economy")
        self.check(rows)
        self.assertEqual(rows[0]["resources"]["memory_peak"], 4_000_000)
        self.assertIn("cpu us/op", text)

    def test_restart_check_fails_on_other_values_and_on_unexpected_keys(self):
        real = g.serve
        for change in (lambda s: dict(s, seed=2), lambda s: dict(s, ops=s["ops"][:-1])):
            def serve(opts, lab, arm, token, s):
                return real(opts, lab, arm, token, change(s) if s["phase"] == "restart" else s)
            with mock.patch.object(g, "serve", serve), self.assertRaises(g.subprocess.CalledProcessError):
                self.run_driver("--native", "--profiles", "ordinary")


if __name__ == "__main__":
    unittest.main()
