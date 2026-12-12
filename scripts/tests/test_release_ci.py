import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_release_ci as gate


class ReleaseCI(unittest.TestCase):
    def test_same_commit_and_latest_success_required(self):
        runs = [dict(path=path, event="push", head_sha="abc", head_branch="main", id=i,
                     head_repository={"full_name": "owner/repo"}, status="completed", conclusion="success")
                for i, path in enumerate(sorted(gate.REQUIRED))]
        self.assertEqual(len(runs), 6)

        def check(rows, extra=0):
            return gate.failures(dict(workflow_runs=rows, total_count=len(rows) + extra), "abc", "owner/repo")

        self.assertFalse(check(runs))
        self.assertTrue(check(runs, 1))
        for i in range(len(runs)):
            self.assertTrue(check(runs[:i] + runs[i + 1:]))
        for field, value in (("head_branch", "other"), ("head_sha", "def"), ("event", "pull_request"),
                             ("head_repository", {"full_name": "fork/repo"}), ("status", "in_progress"),
                             ("conclusion", None), ("conclusion", "skipped"), ("conclusion", "failure")):
            with self.subTest(field=field):
                newer = runs[0] | {"id": 999, field: value}
                self.assertTrue(check([newer] + runs))
                self.assertTrue(check(runs + [newer]))
        self.assertFalse(check(runs + [runs[1] | {"id": 0, "conclusion": "failure"}]))
