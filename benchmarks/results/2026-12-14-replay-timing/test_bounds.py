"""Compare the duration-only bound to all schedules on a small integer clock."""
from bisect import bisect_right
from itertools import product
import unittest

from bounds import upper_bounds, shared_wait


def schedules(durations, wall):
    first, second = durations
    for a in range(wall - first - second + 1):
        for b in range(a + first, wall - second + 1):
            yield [a, b]


class SubmissionTest(unittest.TestCase):
    def test_exhaustive(self):
        wall = 7
        for durations in product(range(1, 4), repeat=4):
            lanes = [durations[:2], durations[2:]]
            bounds = list(upper_bounds(lanes, wall))
            for left, right in product(*(schedules(l, wall) for l in lanes)):
                starts = left + right
                ordered = sorted(starts)
                for i, duration in enumerate(durations):
                    self.assertLessEqual(bisect_right(ordered, starts[i] + duration), bounds[i])

    def test_common_interval(self):
        self.assertEqual(shared_wait([[6, 1], [1, 6]], 8), 4)
        self.assertEqual(shared_wait([[6, 1], [1, 6]], 12), 0)

    def test_invalid(self):
        for lane in [[0], [-1], [3, 5]]:
            with self.assertRaises(ValueError):
                list(upper_bounds([lane], 7))


if __name__ == "__main__":
    unittest.main()
