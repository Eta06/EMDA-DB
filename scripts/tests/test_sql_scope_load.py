"""Check the scope oracle and run a short concurrent trial on a supplied server."""
import os
from pathlib import Path
import unittest

from scripts.benchmarks import sql_scope_load as load


class ScopeLoadTest(unittest.TestCase):
    def test_reject_leaks_false_empty_and_wrong_scalar_types(self):
        row = load.DATA["ordinary"][1]
        cols = load.PROJECTIONS[0]
        found = dict(columns=list(cols), rows=[[row[k] for k in cols]])
        empty = dict(columns=list(cols), rows=[])
        self.assertEqual(load.verify("blue", row, cols, found), "visible")
        self.assertEqual(load.verify("red", row, cols, empty), "hidden")
        for user, reply in (("blue", empty), ("red", found), ("denied", empty),
                            ("operator", dict(found, columns=list(reversed(cols)))),
                            ("operator", dict(found, rows=found["rows"] * 2)),
                            ("operator", dict(found, rows=[[True, "blue", row["label"]]]))):
            with self.subTest(user=user, reply=reply), self.assertRaises(AssertionError):
                load.verify(user, row, cols, reply)
        with self.assertRaises(AssertionError):
            load.verify("operator", load.DATA["economy"][1], cols, found)

    @unittest.skipUnless(os.environ.get("EMDA_SERVER"), "set EMDA_SERVER for the TLS trial")
    def test_simultaneous_scopes(self):
        sdk = load.drill.load_sdk(Path(__file__).resolve().parents[2])
        profiles = load.trial(Path(os.environ["EMDA_SERVER"]).resolve(strict=True), sdk, 128)
        self.assertEqual(set(profiles), {"ordinary", "economy"})
        for cases in profiles.values():
            self.assertEqual(set(cases), {"two", "three", "mixed"})
            for case, result in cases.items():
                expected = ["operator"] * 4
                if case == "mixed":
                    expected = ["operator", "red", "blue", "denied"]
                self.assertEqual([lane["credential"] for lane in result["lanes"]], expected)
                for lane in result["lanes"]:
                    counts = (lane["visible"], lane["hidden"], lane["forbidden"])
                    self.assertEqual(counts, {
                        "operator": (128, 0, 0), "red": (64, 64, 0),
                        "blue": (64, 64, 0), "denied": (0, 0, 128),
                    }[lane["credential"]])
                    self.assertLessEqual(lane["p50_us"], lane["p99_us"])
                    self.assertLessEqual(lane["p99_us"], lane["max_us"])


if __name__ == "__main__":
    if not os.environ.get("EMDA_SERVER"):
        raise SystemExit("EMDA_SERVER must point to the TLS server under test")
    unittest.main()
