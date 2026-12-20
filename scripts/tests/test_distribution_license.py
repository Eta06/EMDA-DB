"""Check the first-party license shipped with each client and the server."""

import json
from pathlib import Path
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[2]


class DistributionLicenseTests(unittest.TestCase):
    def test_sdk_copies_match_server(self):
        cargo = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))["package"]
        self.assertEqual(cargo["license-file"], "LICENSE")
        self.assertNotIn("license", cargo)
        license_text = (ROOT / "LICENSE").read_bytes()
        self.assertIn(b"SPDX-License-Identifier: LicenseRef-EMDA-DB-1.0", license_text.splitlines())
        for sdk in ("python", "node"):
            with self.subTest(sdk=sdk):
                self.assertEqual((ROOT / "sdk" / sdk / "LICENSE").read_bytes(), license_text)

    def test_client_package_metadata(self):
        python = tomllib.loads((ROOT / "sdk/python/pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(python["project"]["license"], "LicenseRef-EMDA-DB-1.0")
        self.assertEqual(python["project"]["license-files"], ["LICENSE"])
        node = json.loads((ROOT / "sdk/node/package.json").read_bytes())
        self.assertEqual(node["license"], "SEE LICENSE IN LICENSE")
