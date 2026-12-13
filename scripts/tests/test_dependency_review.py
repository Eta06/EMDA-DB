"""Exercise lockfile inventory and advisory coverage without a network."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dependency_review as review


class InventoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.metadata = self.root / "metadata.json"
        self.metadata.write_text(json.dumps({
            "packages": [
                dict(id="root", name="database-engine", version="0.9.0"),
                dict(id="a", name="alpha", version="1.0.0", source=review.CRATES),
            ],
            "resolve": dict(root="root", nodes=[
                dict(id="root", features=["server", "packed-sql"],
                     deps=[dict(pkg="a", dep_kinds=[dict(kind="build")])]),
                dict(id="a", deps=[]),
            ]),
        }))
        (self.root / "Cargo.toml").write_text('[package]\nversion="0.9.0"')
        for path in review.LOCKS[:2]:
            target = self.root / path
            target.parent.mkdir(exist_ok=True)
            target.write_text(f'[[package]]\nname="alpha"\nversion="1.0.0"\nsource="{review.CRATES}"\n')
        self.npm = self.root / review.LOCKS[2]
        self.npm.parent.mkdir(parents=True)
        self.npm.write_text(json.dumps(dict(lockfileVersion=3, packages={
            "": {"name": "local"},
            "node_modules/widget": dict(version="1.1.0", resolved="https://registry.npmjs.org/widget"),
            "node_modules/widget/node_modules/@app/helper": dict(version="1.2.0", inBundle=True),
        })))
        self.notices = self.root / review.NOTICES
        self.notices.parent.mkdir()
        self.notices.write_text("@app/helper 1.2.0 (MIT)\n\nlicense\n")

    def test_deduplication_preserves_roles_and_bundled_packages(self):
        report = review.inventory(self.root, self.metadata)
        self.assertNotIn("osv", report)
        self.assertEqual(len(report["packages"]), 3)
        rust, helper, widget = report["packages"]
        self.assertEqual(set(rust["scopes"]), {*review.LOCKS[:2], "linux-normal-or-build"})
        self.assertEqual(helper["name"], "@app/helper")
        self.assertIn("harbor-notice", helper["scopes"])
        self.assertEqual(widget["scopes"], [review.LOCKS[2]])

    def test_unmatched_notice(self):
        self.notices.write_text("@app/helper 9.0.0 (MIT)\n")
        with self.assertRaisesRegex(ValueError, "notice absent"):
            review.inventory(self.root, self.metadata)

    def test_private_package_sources_are_not_queried(self):
        self.npm.write_text(self.npm.read_text().replace("registry.npmjs.org", "private.example"))
        with self.assertRaisesRegex(ValueError, "npm dependency source"):
            review.inventory(self.root, self.metadata)

    def test_missing_crate_in_main_lock(self):
        main = self.root / "Cargo.lock"
        main.write_text(main.read_text().replace("alpha", "beta"))
        with self.assertRaisesRegex(ValueError, "absent from Cargo.lock"):
            review.inventory(self.root, self.metadata)


class AdvisoryTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(name="widget", ecosystem="npm", version="1.0.0", scopes=["local"])

    def test_only_coordinates_sent_and_last_batch_matched(self):
        report = dict(packages=[self.row] * 500 + [dict(self.row, version="1.0.1")])
        with patch.object(review, "query", side_effect=[
            {"results": [{}] * 500}, {"results": [{"vulns": [{"id": "TEST-1"}]}]}
        ]) as query:
            review.check(report)
        self.assertEqual(query.call_args.args[0], [
            dict(package=dict(name="widget", ecosystem="npm"), version="1.0.1")])
        self.assertEqual(report["osv"]["checked"], 501)
        self.assertEqual(report["osv"]["matches"], [
            dict(self.row, version="1.0.1", advisory="TEST-1")])

    def test_incomplete_results_cannot_pass(self):
        for reply in ({}, {"error": "failed"}, {"results": []}, {"results": [{}, {}]},
                      {"results": [{"next_page_token": "more"}]}, {"results": [{"error": 1}]},
                      {"results": [{"vulns": [None]}]}, {"results": [{"vulns": None}]}):
            report = dict(packages=[self.row])
            with self.subTest(reply=reply), patch.object(review, "query", return_value=reply):
                with self.assertRaises(ValueError):
                    review.check(report)
                self.assertNotIn("osv", report)
