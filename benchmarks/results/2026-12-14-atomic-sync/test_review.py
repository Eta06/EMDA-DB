import unittest

from review import summarize


class ReviewTest(unittest.TestCase):
    def setUp(self):
        # Only sync slows down in the last 11 requests.
        self.row = dict(profile="economy", case="A", requests=1024, width=16,
                        verified=16384, bytes_per_value=4096, wall_ns=10240000,
                        request_p50_us=3, request_p99_us=6, keys_s=1600000,
                        windows=[], syncs=[[-1000,-100]])
        for i in range(1024):
            start = i*10000
            end = start + (3000 if i < 1013 else 6000)
            if i == 1016:
                end += 1000
            self.row["windows"].append([start,end])
            self.row["syncs"].append([start+1000,end-1000])
        self.row["syncs"].append([10240001,10240100])

    def test_sync_only(self):
        stats = summarize(self.row)
        self.assertAlmostEqual(stats["sync_excess_pct"],100)
        self.assertEqual(stats["rest_p99"],2)
        self.assertAlmostEqual(stats["sync_excess_no_max_pct"],100)

    def test_delay_outside_sync(self):
        for a in self.row["syncs"][1:-1]:
            a[1] = a[0]+1000
        self.assertEqual(summarize(self.row)["sync_excess_pct"],0)

    def test_refuse_missing_extra_crossing_and_gap(self):
        for replacement in ([], [[100,200],[300,400]], [[-100,200]], [[2500,3500]], [[4100,4200]]):
            bad = dict(self.row, syncs=self.row["syncs"][:1]+replacement+self.row["syncs"][2:])
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                summarize(bad)

    def test_controls_have_no_events(self):
        self.row["case"] = "a"
        with self.assertRaises(ValueError):
            summarize(self.row)
        self.row["syncs"] = []
        self.assertNotIn("sync_mean",summarize(self.row))
