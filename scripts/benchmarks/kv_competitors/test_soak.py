from contextlib import redirect_stderr
from io import StringIO
import unittest
from unittest.mock import Mock

from scripts.benchmarks.kv_competitors.soak import operation, parse_args, summary


class SoakTest(unittest.TestCase):
    def test_bounds_and_percentiles(self):
        for flag, value in [("--keys", 1), ("--keys", 16385), ("--cycles", 0), ("--interval", 61)]:
            with self.subTest(flag=flag), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                parse_args(["server", "ordinary", flag, str(value)])
        self.assertEqual(summary(list(range(100, 0, -1))),
                         {"count": 100, "p50_us": 50, "p99_us": 99, "max_us": 100})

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
