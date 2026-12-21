"""Exercise deterministic portable offline Harbor Web zip packaging via CLI."""

import hashlib
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile

REPOSITORY = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY / "scripts" / "package_harbor_web.py"

sys.path.insert(0, str(REPOSITORY / "scripts"))
import package_harbor_web as packager  # noqa: E402

SAMPLE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self' file:; style-src 'self' file: 'unsafe-inline'; font-src data:; img-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'">
  <title>Harbor</title>
  <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'%3E%3C/svg%3E">
  <link rel="stylesheet" href="./assets/harbor.css">
  <script src="./theme.js"></script>
  <script src="./schema.js" defer></script>
  <script src="./assets/harbor.js" defer></script>
</head>
<body><div id="root"></div></body>
</html>
"""

SAMPLE_CSS = "@font-face{font-family:Geist;src:url(data:font/woff2;base64,AAAA) format('woff2')}body{margin:0}\n"
SAMPLE_LICENSE = "EMDA-DB License 1.0\nSPDX-License-Identifier: LicenseRef-EMDA-DB-1.0\n"
SAMPLE_NOTICE = "EMDA Attribution & Notices\n"
SAMPLE_LICENSES_TXT = "@fontsource-variable/geist 5.3.1 (OFL-1.1)\n\nSIL OFL 1.1\n"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class PackageHarborWebTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp_dir = Path(temp.name)
        self.root = self.temp_dir / "repo"
        self.output = self.temp_dir / "out"
        self.version = "1.2.3-rc.1"
        self.prefix = f"emda-harbor-web-{self.version}"
        self.archive = f"{self.prefix}.zip"

        self.write("Cargo.toml", f'[package]\nname = "database-engine"\nversion = "{self.version}"\n')
        self.write("LICENSE", SAMPLE_LICENSE)
        self.write("NOTICE", SAMPLE_NOTICE)
        self.write("apps/harbor/index.html", SAMPLE_HTML)
        self.write("apps/harbor/theme.js", "(function(){'use strict';window.HarborTheme={};})();\n")
        self.write("apps/harbor/schema.js", "(function(){'use strict';window.HarborSchema={};})();\n")
        self.write("apps/harbor/assets/harbor.css", SAMPLE_CSS)
        self.write("apps/harbor/assets/harbor.js", "(function(){'use strict';console.log('harbor');})();\n")
        self.write("apps/harbor/assets/LICENSES.txt", SAMPLE_LICENSES_TXT)
        # Extra files in apps/harbor that must never be packaged into the offline zip.
        self.write("apps/harbor/live.js", "fetch('/control');\n")
        self.write("apps/harbor/tests/fixtures/sample-bundle.json", '{"projects":[]}\n')

    def write(self, relative: str, content: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def run_cli(self, *extra: str, output_dir: Path | None = None, root: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--output-dir",
                str(output_dir if output_dir is not None else self.output),
                "--root",
                str(root if root is not None else self.root),
                *extra,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_rejected(self, result: subprocess.CompletedProcess[str], fragment: str) -> None:
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(fragment, result.stderr)

    def test_build_layout_checksums_readme_and_verify(self) -> None:
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        expected_zip = self.output / self.archive
        self.assertEqual(result.stdout.strip(), str(expected_zip))
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), ["SHA256SUMS", self.archive])

        zip_bytes = expected_zip.read_bytes()
        outer_sums = (self.output / "SHA256SUMS").read_text(encoding="utf-8")
        self.assertEqual(outer_sums, f"{sha256_hex(zip_bytes)}  {self.archive}\n")

        expected_rel_paths = [
            "LICENSE",
            "NOTICE",
            "README.md",
            "SHA256SUMS",
            "assets/LICENSES.txt",
            "assets/harbor.css",
            "assets/harbor.js",
            "index.html",
            "schema.js",
            "theme.js",
        ]
        with zipfile.ZipFile(expected_zip, "r") as zf:
            self.assertIsNone(zf.testzip())
            infos = zf.infolist()
            self.assertEqual([i.filename for i in infos], [f"{self.prefix}/{p}" for p in expected_rel_paths])
            files: dict[str, bytes] = {}
            for info in infos:
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)
                self.assertEqual(info.create_system, 3)
                self.assertEqual(info.external_attr, (stat.S_IFREG | 0o644) << 16)
                self.assertEqual(info.extra, b"")
                self.assertEqual(info.comment, b"")
                rel = info.filename.removeprefix(f"{self.prefix}/")
                files[rel] = zf.read(info)

        self.assertNotIn("live.js", files)
        self.assertNotIn("tests/fixtures/sample-bundle.json", files)

        internal_lines = files["SHA256SUMS"].decode("utf-8").splitlines()
        self.assertEqual(len(internal_lines), len(expected_rel_paths) - 1)
        for line in internal_lines:
            digest_hex, rel = line.split("  ")
            self.assertEqual(digest_hex, sha256_hex(files[rel]))

        readme = files["README.md"].decode("utf-8")
        self.assertIn(self.version, readme)
        self.assertIn("Windows", readme)
        self.assertIn("macOS", readme)
        self.assertIn("Linux", readme)
        self.assertIn("Get-FileHash", readme)
        self.assertIn("shasum -a 256 -c SHA256SUMS", readme)
        self.assertIn("sha256sum -c SHA256SUMS", readme)
        self.assertIn("connect-src 'none'", readme)
        self.assertIn("assets/LICENSES.txt", readme)

        verify_result = self.run_cli("--verify")
        self.assertEqual(verify_result.returncode, 0, verify_result.stderr)
        self.assertEqual(verify_result.stdout.strip(), str(expected_zip))

    def test_deterministic_across_runs_mtimes_and_modes(self) -> None:
        first_dir = self.temp_dir / "run1"
        second_dir = self.temp_dir / "run2"

        first_res = self.run_cli(output_dir=first_dir)
        self.assertEqual(first_res.returncode, 0, first_res.stderr)

        # Mutate timestamps and file permissions of inputs before running again.
        (self.root / "LICENSE").chmod(0o600)
        os.utime(self.root / "apps/harbor/index.html", (1700000000, 1700000000))
        os.utime(self.root / "apps/harbor/assets/harbor.js", (1800000000, 1800000000))

        second_res = self.run_cli(output_dir=second_dir)
        self.assertEqual(second_res.returncode, 0, second_res.stderr)

        for name in (self.archive, "SHA256SUMS"):
            self.assertEqual(
                (first_dir / name).read_bytes(),
                (second_dir / name).read_bytes(),
                f"{name} must be byte-for-byte deterministic",
            )

    def test_rejects_invalid_cargo_versions(self) -> None:
        cases = (
            ("", "invalid Cargo.toml version"),
            ("1.0", "invalid Cargo.toml version"),
            ("v1.0.0", "invalid Cargo.toml version"),
            ("1.0.0-rc.01", "leading zeroes"),
            ("1.0.0/../evil", "invalid Cargo.toml version"),
            ("1.0.0 alpha", "invalid Cargo.toml version"),
        )
        for bad_version, expected_error in cases:
            with self.subTest(version=bad_version):
                self.write("Cargo.toml", f'[package]\nname = "database-engine"\nversion = "{bad_version}"\n')
                self.assert_rejected(self.run_cli(), expected_error)
                self.assertFalse(self.output.exists())

    def test_rejects_missing_or_empty_required_inputs(self) -> None:
        required = [
            "Cargo.toml",
            "LICENSE",
            "NOTICE",
            "apps/harbor/index.html",
            "apps/harbor/theme.js",
            "apps/harbor/schema.js",
            "apps/harbor/assets/harbor.css",
            "apps/harbor/assets/harbor.js",
            "apps/harbor/assets/LICENSES.txt",
        ]
        for rel in required:
            path = self.root / rel
            saved = path.read_bytes()
            with self.subTest(missing=rel):
                path.unlink()
                self.assert_rejected(self.run_cli(), "is missing")
                self.assertFalse(self.output.exists())
                path.write_bytes(saved)
            with self.subTest(empty=rel):
                path.write_bytes(b"")
                self.assert_rejected(self.run_cli(), "is empty")
                self.assertFalse(self.output.exists())
                path.write_bytes(saved)

    def test_rejects_symlinks_in_inputs(self) -> None:
        target = self.temp_dir / "external-license"
        target.write_text(SAMPLE_LICENSE, encoding="utf-8")
        (self.root / "LICENSE").unlink()
        (self.root / "LICENSE").symlink_to(target)
        self.assert_rejected(self.run_cli(), "symlink")
        self.assertFalse(self.output.exists())

        # Restore LICENSE and replace apps/harbor/assets with a symlinked directory.
        (self.root / "LICENSE").unlink()
        self.write("LICENSE", SAMPLE_LICENSE)
        external_assets = self.temp_dir / "external-assets"
        external_assets.mkdir()
        assets_dir = self.root / "apps/harbor/assets"
        for child in list(assets_dir.iterdir()):
            (external_assets / child.name).write_bytes(child.read_bytes())
            child.unlink()
        assets_dir.rmdir()
        assets_dir.symlink_to(external_assets, target_is_directory=True)
        self.assert_rejected(self.run_cli(), "symlink")
        self.assertFalse(self.output.exists())

    def test_rejects_non_offline_html_css_js_and_license(self) -> None:
        cases = [
            (
                "apps/harbor/index.html",
                SAMPLE_HTML.replace("connect-src 'none'", "connect-src 'self'"),
                "connect-src 'none'",
            ),
            (
                "apps/harbor/index.html",
                SAMPLE_HTML.replace('<script src="./assets/harbor.js" defer></script>', '<script type="module" src="./assets/harbor.js"></script>'),
                'type="module"',
            ),
            (
                "apps/harbor/index.html",
                SAMPLE_HTML.replace("</head>", '<script src="https://cdn.example.com/x.js"></script></head>'),
                "non-local URL",
            ),
            (
                "apps/harbor/index.html",
                SAMPLE_HTML.replace("</head>", '<script src="./live.js"></script></head>'),
                "live.js",
            ),
            (
                "apps/harbor/index.html",
                SAMPLE_HTML.replace("</head>", '<script src="./extra.js"></script></head>'),
                "unpackaged local asset",
            ),
            (
                "apps/harbor/index.html",
                SAMPLE_HTML.replace('<script src="./schema.js" defer></script>', ""),
                "missing required local asset references",
            ),
            (
                "apps/harbor/assets/harbor.css",
                "@font-face{src:url(geist.woff2)}",
                "geist.woff2",
            ),
            (
                "apps/harbor/assets/harbor.css",
                "body{background:url(https://example.com/bg.png)}",
                "non-inlined url()",
            ),
            (
                "apps/harbor/assets/harbor.css",
                '@import "./other.css";\nbody{}',
                "@import",
            ),
            (
                "apps/harbor/theme.js",
                "fetch('https://example.com');\n",
                "network APIs",
            ),
            (
                "apps/harbor/assets/harbor.js",
                "window.HarborSampleData = [];\n",
                "forbidden sample-mode token",
            ),
            (
                "LICENSE",
                "MIT License without SPDX identifier\n",
                "SPDX-License-Identifier: LicenseRef-EMDA-DB-1.0",
            ),
        ]
        for rel, bad_content, expected_error in cases:
            path = self.root / rel
            saved = path.read_bytes()
            with self.subTest(rel=rel, expected_error=expected_error):
                path.write_text(bad_content, encoding="utf-8")
                self.assert_rejected(self.run_cli(), expected_error)
                self.assertFalse(self.output.exists())
                path.write_bytes(saved)

    def test_rejects_non_empty_or_file_output_dir(self) -> None:
        self.output.mkdir(parents=True)
        marker = self.output / "existing.txt"
        marker.write_text("keep\n", encoding="utf-8")
        self.assert_rejected(self.run_cli(), "output directory is not empty")
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep\n")

        file_path = self.temp_dir / "not-a-dir"
        file_path.write_text("file\n", encoding="utf-8")
        self.assert_rejected(self.run_cli(output_dir=file_path), "output path is not a directory")

    def test_verify_detects_tampering_and_non_canonical_zip(self) -> None:
        self.assertEqual(self.run_cli().returncode, 0)
        archive_path = self.output / self.archive
        sums_path = self.output / "SHA256SUMS"
        original_zip = archive_path.read_bytes()
        original_sums = sums_path.read_bytes()

        # 1. Extra file in output dir.
        extra = self.output / "stray.txt"
        extra.write_text("stray\n", encoding="utf-8")
        self.assert_rejected(self.run_cli("--verify"), "artifact directory must contain exactly")
        extra.unlink()

        # 2. Outer SHA256SUMS mismatch.
        sums_path.write_text(f"{'0' * 64}  {self.archive}\n", encoding="utf-8")
        self.assert_rejected(self.run_cli("--verify"), "archive does not match SHA256SUMS")
        sums_path.write_bytes(original_sums)

        # 3. Non-canonical timestamp inside zip with updated outer checksum.
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(original_zip), "r") as src, zipfile.ZipFile(
            buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
        ) as dst:
            for info in src.infolist():
                clone = zipfile.ZipInfo(info.filename, date_time=(2026, 1, 1, 0, 0, 0))
                clone.compress_type = info.compress_type
                clone.create_system = info.create_system
                clone.external_attr = info.external_attr
                dst.writestr(clone, src.read(info))
        rewritten = buf.getvalue()
        archive_path.write_bytes(rewritten)
        sums_path.write_text(f"{sha256_hex(rewritten)}  {self.archive}\n", encoding="utf-8")
        self.assert_rejected(self.run_cli("--verify"), "timestamp is not canonical")

        # 4. Content tampered without updating internal SHA256SUMS (only outer checksum refreshed).
        _, files = packager.collect_package_files(self.root)
        stale = dict(files)
        stale["theme.js"] = stale["theme.js"] + b"// stale\n"
        stale_zip = packager.canonical_zip(stale, self.prefix)
        archive_path.write_bytes(stale_zip)
        sums_path.write_text(f"{sha256_hex(stale_zip)}  {self.archive}\n", encoding="utf-8")
        self.assert_rejected(self.run_cli("--verify"), "internal SHA256SUMS")

        # 5. Content tampered with refreshed internal & external checksums.
        tampered = {k: v for k, v in files.items() if k != "SHA256SUMS"}
        tampered["theme.js"] = tampered["theme.js"] + b"// tampered\n"
        tampered["SHA256SUMS"] = packager.checksum_lines(tampered)
        tampered_zip = packager.canonical_zip(tampered, self.prefix)
        archive_path.write_bytes(tampered_zip)
        sums_path.write_text(f"{sha256_hex(tampered_zip)}  {self.archive}\n", encoding="utf-8")
        self.assert_rejected(self.run_cli("--verify"), "packaged theme.js differs from expected source")

    def test_packages_real_repository_cleanly_and_extracts_portably(self) -> None:
        out1 = self.temp_dir / "real-1"
        out2 = self.temp_dir / "real-2"
        # Exercise default CLI invocation using only --output-dir (default --root).
        res1 = subprocess.run(
            [sys.executable, str(SCRIPT), "--output-dir", str(out1)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res1.returncode, 0, res1.stderr)
        res2 = self.run_cli(output_dir=out2, root=REPOSITORY)
        self.assertEqual(res2.returncode, 0, res2.stderr)

        version = packager.read_cargo_version(REPOSITORY)
        zip_name = packager.archive_filename(version)
        prefix = packager.package_name(version)
        self.assertEqual((out1 / zip_name).read_bytes(), (out2 / zip_name).read_bytes())
        self.assertEqual((out1 / "SHA256SUMS").read_bytes(), (out2 / "SHA256SUMS").read_bytes())

        verify_res = self.run_cli("--verify", output_dir=out1, root=REPOSITORY)
        self.assertEqual(verify_res.returncode, 0, verify_res.stderr)

        unpack_dir = self.temp_dir / "unpacked"
        with zipfile.ZipFile(out1 / zip_name, "r") as zf:
            zf.extractall(unpack_dir)

        extracted_root = unpack_dir / prefix
        self.assertTrue(extracted_root.is_dir())
        for member, source_rel in packager.SOURCE_FILES.items():
            self.assertEqual(
                (extracted_root / member).read_bytes(),
                (REPOSITORY / source_rel).read_bytes(),
                f"extracted {member} must match {source_rel}",
            )

        # Verify extracted internal SHA256SUMS against files on disk.
        for line in (extracted_root / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            expected_hash, rel = line.split("  ")
            self.assertEqual(sha256_hex((extracted_root / rel).read_bytes()), expected_hash)

        # Confirm the extracted CSS embeds the local Geist font data URI and live.js is absent.
        self.assertIn("data:font/woff2;base64,", (extracted_root / "assets/harbor.css").read_text(encoding="utf-8"))
        self.assertFalse((extracted_root / "live.js").exists())


if __name__ == "__main__":
    unittest.main()
