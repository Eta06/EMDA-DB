"""Small counterexamples for the paired decision rule in report.py."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import report


def sample(rates, tails=None):
    """Each tuple describes an A/B comparison, regardless of execution order."""
    if tails is None:
        tails = [(100, 100)] * 12
    rows = []
    for i, (rate, tail) in enumerate(zip(rates, tails, strict=True)):
        for j in ((0, 1) if i % 2 == 0 else (1, 0)):
            rows.append(dict(reads_s=rate[j], p50_us=1, p99_us=tail[j], reads=10,
                             hits=10, misses=0, cache_bytes=512))
    return rows


class ReviewCriteria(unittest.TestCase):
    def evaluate(self, rows, **kwargs):
        with redirect_stdout(StringIO()):
            return report.summary("synthetic", rows, **kwargs)

    def test_ties_and_exact_limits(self):
        self.assertEqual(self.evaluate(sample([(100, 97)] * 12, [(100, 110)] * 12)), 240)
        self.assertEqual(self.evaluate(sample([(100, 96)] * 8 + [(100, 100)] * 4)), 240)
        self.assertEqual(self.evaluate(sample([(100, 99)] * 12)), 240)

    def test_nine_large_paired_changes_hidden_by_the_medians(self):
        rates = [(100, 96)] * 5 + [(200, 192)] * 4 + [(100, 300)] * 2 + [(200, 300)]
        tails = [(200, 240)] * 5 + [(100, 120)] * 4 + [(200, 50)] * 2 + [(100, 50)]
        for rows in (sample(rates), sample([(100, 100)] * 12, tails)):
            with self.assertRaisesRegex(ValueError, "regression review"):
                self.evaluate(rows)

    def test_median_shift_with_nine_losses_but_only_seven_above_limit(self):
        rates = [(100, 96)] * 7 + [(100, 99)] * 2 + [(100, 101)] * 3
        with self.assertRaisesRegex(ValueError, "regression review"):
            self.evaluate(sample(rates))

    def test_required_gain_and_equal_work(self):
        with self.assertRaisesRegex(ValueError, "did not improve"):
            self.evaluate(sample([(100, 100)] * 12), require_gain=True)
        rows = sample([(100, 105)] * 12)
        self.assertEqual(self.evaluate(rows, require_gain=True), 240)
        with self.assertRaises(ValueError):
            self.evaluate(rows[:-1])
        rows[-1]["hits"] -= 1
        with self.assertRaises(ValueError):
            self.evaluate(rows)

    def test_invalid_manifest(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "binaries.sha256"
            original = Path(__file__).with_name(path.name).read_text()
            for text in (original + original.splitlines()[0], "!" + original[1:]):
                path.write_text(text)
                with self.assertRaises(ValueError):
                    report.read_hashes(root)


if __name__ == "__main__":
    unittest.main()
