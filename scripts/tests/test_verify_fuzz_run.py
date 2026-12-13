import unittest

from scripts.verify_fuzz_run import verify


class FuzzRunTests(unittest.TestCase):
    def setUp(self):
        self.commit = "1" * 40
        jobs = [dict(name=f"Recovery fuzzing / shard {i}", conclusion="success") for i in range(1, 5)]
        self.run = dict(headSha=self.commit, conclusion="success", workflowName="Recovery fuzzing",
                        databaseId=123, jobs=jobs)
        self.targets = {f"case{i}" for i in range(4)}
        starts = [f"{job['name']}\tstep\tRunning `fuzz/target/x86_64-unknown-linux-gnu/release/"
                  f"case{i} -max_total_time=60`\n" for i, job in enumerate(jobs)]
        ends = [f"{job['name']}\tstep\tDone {i+1} runs in 61 second(s)\n" for i, job in enumerate(jobs)]
        self.log = "".join(starts + ends[::-1]).encode()

    def test_interleaved_shards(self):
        result = verify(self.run, self.log, self.commit, self.targets)
        self.assertEqual(result["runs"], 10)
        self.assertEqual(result["targets"]["case3"], dict(shard=4, runs=4, seconds=61))

    def test_missing_duplicate_and_short_campaigns(self):
        for log in (self.log.split(b"Done 1")[0], self.log * 2,
                    self.log.replace(b"case3", b"case1"), self.log.replace(b"61 second", b"5 second"),
                    self.log.replace(b"4 runs", b"0 runs"), self.log.replace(b"time=60", b"time=1")):
            with self.assertRaises(ValueError):
                verify(self.run, log, self.commit, self.targets)

    def test_wrong_revision_or_incomplete_jobs(self):
        for change in (dict(headSha="0" * 40), dict(conclusion="cancelled"), dict(workflowName="CI"),
                       dict(jobs=self.run["jobs"][:3])):
            with self.assertRaises(ValueError):
                verify(dict(self.run, **change), self.log, self.commit, self.targets)
