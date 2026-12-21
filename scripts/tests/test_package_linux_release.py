"""Exercise Linux release packaging offline through its command-line interface."""

import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest

REPOSITORY = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY / "scripts" / "package_linux_release.py"
CRATES = "registry+https://github.com/rust-lang/crates.io-index"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
NAME = "emda-db-0.1.0-x86_64-unknown-linux-gnu"
ARCHIVE = f"{NAME}.tar.gz"


def elf(machine=62, kind=3, payload=b"server"):
    header = bytearray(64)
    header[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HH", header, 16, kind, machine)
    return bytes(header) + payload


class PackageLinuxReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.root = self.directory / "source"
        self.write(self.root / "Cargo.toml", '[package]\nname = "database-engine"\nversion = "0.1.0"\n')
        self.lock = self.root / "Cargo.lock"
        self.write(self.lock, f'[[package]]\nname="dep"\nversion="1.0.0"\nsource="{CRATES}"\nchecksum="{"a"*64}"\n')
        self.write(self.root / "LICENSE", "license text\n")
        self.write(self.root / "NOTICE", "notice text\n")
        self.write(self.root / "docs" / "LINUX_RELEASE.md", "# Readme\n")
        self.binary = self.directory / "emda-server"
        self.binary.write_bytes(elf())
        self.crate = self.directory / "registry" / "dep-1.0.0"
        self.write(self.crate / "Cargo.toml", "")
        self.write(self.crate / "LICENSE-MIT", "dependency license\n")
        self.metadata = self.directory / "metadata.json"
        self.write_metadata()
        self.output = self.directory / "dist"

    def test_native_targets_round_trip_and_refuse_mismatches(self):
        self.write(self.root / "docs" / "PLATFORM_BUILDS.md", "Native archive\n")

        def mach(cpu, platform=1, kind=2):
            return (struct.pack("<8I", 0xfeedfacf, cpu, 0, kind, 1, 24, 0, 0)
                    + struct.pack("<6I", 0x32, 24, platform, 0, 0, 0))

        arm = "aarch64-apple-darwin"
        intel = "x86_64-apple-darwin"
        linux = "aarch64-unknown-linux-gnu"
        for target, binary in [(arm, mach(0x100000c)), (intel, mach(0x1000007)),
                               (linux, elf(machine=183))]:
            with self.subTest(target=target):
                self.binary.write_bytes(binary)
                output = self.directory / target
                flags = ["--target", target, "--cargo-metadata", str(self.metadata)]
                result = self.run_script("build", "--binary", str(self.binary),
                                         "--output", str(output), *flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                result = self.run_script("verify", "--directory", str(output), *flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                with tarfile.open(output / f"emda-db-0.1.0-{target}.tar.gz") as archive:
                    info = archive.extractfile(f"emda-db-0.1.0-{target}/BUILD-INFO.json")
                    self.assertEqual(json.load(info)["target"], target)
                self.assertNotEqual(self.run_script("verify", "--directory", str(output)).returncode, 0)

        for target, binary in [(linux, elf()), (arm, elf(machine=183)),
                               (intel, mach(0x100000c)), (arm, mach(0x100000c, 2)),
                               (arm, mach(0x100000c, kind=6)), (arm, mach(0x100000c)[:-1])]:
            self.binary.write_bytes(binary)
            result = self.run_script("build", "--binary", str(self.binary), "--target", target,
                                     "--cargo-metadata", str(self.metadata), "--output", str(self.output))
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertFalse(self.output.exists())

    def test_review_binds_only_the_verified_archive_and_graph(self):
        import argparse
        import copy
        sys.path.insert(0, str(REPOSITORY / "scripts"))
        self.addCleanup(sys.path.pop, 0)
        import dependency_review as review

        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        args = argparse.Namespace(root=self.root, directory=self.output,
            commit=COMMIT, tag="v0.1.0", source_date_epoch=1700000000, cargo_metadata=self.metadata)
        report = dict(inputs_sha256={"Cargo.lock": hashlib.sha256(self.lock.read_bytes()).hexdigest()},
                      packages=[dict(name="dep", version="1.0.0", ecosystem="crates.io",
                                     scopes=["linux-normal-or-build"])])
        for fault in ("commit", "lock", "scope", "version"):
            candidate = copy.deepcopy(report)
            params = copy.copy(args)
            if fault == "commit":
                params.commit = "a" * 40
            elif fault == "lock":
                candidate["inputs_sha256"]["Cargo.lock"] = "0" * 64
            elif fault == "scope":
                candidate["packages"][0]["scopes"] = ["Cargo.lock"]
            else:
                candidate["packages"][0]["version"] = "1.1.0"
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                review.bind_release(candidate, params)
            self.assertNotIn("linux_release", candidate)
        review.bind_release(report, args)
        release = report["linux_release"]
        self.assertEqual(release["commit"], COMMIT)
        self.assertEqual(release["archive_sha256"], hashlib.sha256((self.output / ARCHIVE).read_bytes()).hexdigest())
        self.assertEqual(release["binary_sha256"], hashlib.sha256(elf()).hexdigest())

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def write_metadata(self, version="0.1.0"):
        def package(key, name, release, manifest):
            return {"id": key, "name": name, "version": release, "license": "MIT",
                    "source": CRATES if key != "root" else None, "license_file": None, "manifest_path": str(manifest)}

        def node(key, *deps):
            return {"id": key, "features": ["server", "packed-sql"] if key == "root" else [],
                    "deps": [{"pkg": pkg, "dep_kinds": [{"kind": kind}]} for pkg, kind in deps]}

        self.metadata.write_text(json.dumps({
            "packages": [
                package("root", "database-engine", version, self.root / "Cargo.toml"),
                package("dep", "dep", "1.0.0", self.crate / "Cargo.toml"),
                # Reachable only as a dev dependency, so it needs no license here.
                package("dev", "dev-only", "1.0.0", self.directory / "absent" / "Cargo.toml"),
            ],
            "resolve": {"root": "root", "nodes": [
                node("root", ("dep", None), ("dev", "dev")), node("dep"), node("dev"),
            ]},
        }))

    def run_script(self, command, *extra, tag="v0.1.0", commit=COMMIT, epoch="1700000000"):
        return subprocess.run(
            [sys.executable, str(SCRIPT), command, "--tag", tag, "--commit", commit,
             "--source-date-epoch", epoch, "--root", str(self.root), *extra],
            capture_output=True, text=True, check=False,
        )

    def build(self, output=None, **options):
        return self.run_script(
            "build", "--binary", str(self.binary), "--cargo-metadata", str(self.metadata),
            "--output", str(output or self.output), **options,
        )

    def verify(self, **options):
        return self.run_script("verify", "--directory", str(self.output), **options)

    def assert_rejected(self, result, message):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(message, result.stderr)

    def built(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)

    def members(self):
        with tarfile.open(self.output / ARCHIVE, "r:gz") as archive:
            return {m.name: (m, archive.extractfile(m).read()) for m in archive.getmembers()}

    def rewrite(self, change):
        """Re-pack the archive after ``change`` and refresh the outer checksum."""
        members = list(self.members().values())
        change(members)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            for info, data in members:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        compressed = gzip.compress(buffer.getvalue(), mtime=0)
        (self.output / ARCHIVE).write_bytes(compressed)
        (self.output / "SHA256SUMS").write_text(f"{hashlib.sha256(compressed).hexdigest()}  {ARCHIVE}\n")

    def test_vendored_notices_keep_distinct_paths_and_verify_contents(self):
        nested = self.crate / "vendor" / "b" / "LICENSE-MIT"
        self.write(nested, "second component\n")
        self.write(self.crate / "vendor/a/LICENSE-MIT", "first component\n")
        self.write(self.crate / "vendor/a/NOTICE", "attribution\n")
        self.built()
        data = self.members()[f"{NAME}/THIRD_PARTY_LICENSES.txt"][1]
        self.assertIn(b"--- LICENSE-MIT ---\ndependency license\n"
                      b"--- vendor/a/LICENSE-MIT ---\nfirst component\n"
                      b"--- vendor/a/NOTICE ---\nattribution\n"
                      b"--- vendor/b/LICENSE-MIT ---\nsecond component\n", data)
        self.write(nested, "changed component\n")
        result = self.run_script("verify", "--directory", str(self.output),
                                 "--cargo-metadata", str(self.metadata))
        self.assert_rejected(result, "differs from the Cargo dependency graph")

    def test_nested_notice_does_not_replace_the_crate_license(self):
        (self.crate / "LICENSE-MIT").unlink()
        self.write(self.crate / "vendor/LICENSE", "component only\n")
        self.assert_rejected(self.build(), "no license file found for dep")
        self.write(self.crate / "legal/terms.txt", "declared crate license\n")
        graph = json.loads(self.metadata.read_text())
        dep = next(pkg for pkg in graph["packages"] if pkg["name"] == "dep")
        dep["license_file"] = "legal/terms.txt"
        self.metadata.write_text(json.dumps(graph))
        self.built()
        text = self.members()[f"{NAME}/THIRD_PARTY_LICENSES.txt"][1]
        self.assertIn(b"--- legal/terms.txt ---\ndeclared crate license\n", text)

    def test_notice_walk_refuses_linked_subtrees_and_external_declarations(self):
        link = self.crate / "vendor"
        link.symlink_to(self.root, target_is_directory=True)
        self.assert_rejected(self.build(), "symlink in release dependency")
        link.unlink()
        graph = json.loads(self.metadata.read_text())
        dep = next(pkg for pkg in graph["packages"] if pkg["name"] == "dep")
        dep["license_file"] = str(self.root / "LICENSE")
        self.metadata.write_text(json.dumps(graph))
        self.assert_rejected(self.build(), "external declared license file")

    def test_transitive_build_licenses_and_graph_verification(self):
        graph = json.loads(self.metadata.read_text())
        tool = self.directory / "build-tool"
        self.write(tool / "LICENSE", "build tool terms\n")
        self.lock.write_text(self.lock.read_text() +
                             f'[[package]]\nname="tool"\nversion="1.2.3"\nsource="{CRATES}"\nchecksum="{"b"*64}"\n')
        graph["packages"].append(dict(id="tool", source=CRATES, name="tool", version="1.2.3",
                                      manifest_path=str(tool / "Cargo.toml"), license="MIT"))
        nodes = graph["resolve"]["nodes"]
        nodes[1]["deps"].append({"pkg": "tool", "dep_kinds": [{"kind": "build"}]})
        nodes.append({"id": "tool", "deps": []})
        self.metadata.write_text(json.dumps(graph))
        self.built()
        text = self.members()[f"{NAME}/THIRD_PARTY_LICENSES.txt"][1]
        info = json.loads(self.members()[f"{NAME}/BUILD-INFO.json"][1])
        self.assertEqual([item["name"] for item in info["crates_io"]], ["dep", "tool"])
        self.assertEqual(info["crates_io"][1]["checksum"], "b" * 64)
        self.assertIn(b"tool 1.2.3 (MIT)", text)
        self.assertIn(b"build tool terms", text)
        self.assertNotIn(b"dev-only", text)

        def verify_graph():
            return self.run_script("verify", "--directory", str(self.output),
                                   "--cargo-metadata", str(self.metadata))

        self.assertEqual(verify_graph().returncode, 0)
        self.write(tool / "LICENSE", "different terms\n")
        self.assert_rejected(verify_graph(), "differs from the Cargo dependency graph")
        (tool / "LICENSE").unlink()
        self.assert_rejected(verify_graph(), "no license file found for tool")

    def test_lock_binding_before_and_after_packaging(self):
        original = self.lock.read_text()
        for changed in (original.replace("1.0.0", "1.0.1"), original.replace("a" * 64, "abc"),
                        original + original, original.replace(CRATES, "git+file:///elsewhere")):
            self.lock.write_text(changed)
            self.assert_rejected(self.build(), "Cargo.lock")
            self.assertFalse(self.output.exists())
        self.lock.write_text(original)
        self.built()
        for changed in (original + "# edited", original.replace("a" * 64, "b" * 64)):
            self.lock.write_text(changed)
            self.assert_rejected(self.verify(), "BUILD-INFO.json does not match")

    def test_offline_verification_binds_notice_labels_even_with_refreshed_checksums(self):
        self.built()

        def change_label(members):
            for index, (member, data) in enumerate(members):
                if member.name.endswith("THIRD_PARTY_LICENSES.txt"):
                    members[index] = member, data.replace(b"(MIT)", b"(ISC)")
            for index, (member, _) in enumerate(members):
                if member.name.endswith("/SHA256SUMS"):
                    members[index] = member, "".join(
                        f"{hashlib.sha256(body).hexdigest()}  {item.name.removeprefix(NAME + '/')}\n"
                        for item, body in members if item is not member
                    ).encode()

        self.rewrite(change_label)
        self.assert_rejected(self.verify(), "BUILD-INFO.json does not match")

    def test_foreign_metadata_cannot_claim_a_registry_checksum(self):
        graph = json.loads(self.metadata.read_text())
        graph["packages"][1]["source"] = None
        self.metadata.write_text(json.dumps(graph))
        self.assert_rejected(self.build(), "crates.io release dependency")

    def test_license_cannot_introduce_another_crate_header(self):
        self.write(self.crate / "LICENSE-MIT", "terms\n" + "=" * 72 + "\nother 1.2.3 (MIT)\n--- LICENSE ---\nx")
        self.assert_rejected(self.build(), "ambiguous crate notice separator")

    def test_metadata_missing_release_feature(self):
        graph = json.loads(self.metadata.read_text())
        graph["resolve"]["nodes"][0]["features"].remove("packed-sql")
        self.metadata.write_text(json.dumps(graph))
        self.assert_rejected(self.build(), "lacks release features")

    def test_package_contents_metadata_and_checksums(self):
        self.built()
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), ["SHA256SUMS", ARCHIVE])
        members = self.members()
        files = {name.removeprefix(f"{NAME}/"): data for name, (_, data) in members.items()}
        self.assertEqual(sorted(files), [
            "BUILD-INFO.json", "LICENSE", "NOTICE", "README.md", "SHA256SUMS",
            "THIRD_PARTY_LICENSES.txt", "bin/emda-server",
        ])
        info = json.loads(files["BUILD-INFO.json"])
        self.assertEqual((info["version"], info["commit"]), ("0.1.0", COMMIT))
        self.assertEqual(info["binary_sha256"], hashlib.sha256(elf()).hexdigest())
        self.assertEqual(info["cargo_lock_sha256"], hashlib.sha256(self.lock.read_bytes()).hexdigest())
        self.assertEqual(info["crates_io"], [dict(name="dep", version="1.0.0", license="MIT", checksum="a" * 64)])
        self.assertIn(b"dependency license", files["THIRD_PARTY_LICENSES.txt"])
        self.assertNotIn(b"dev-only", files["THIRD_PARTY_LICENSES.txt"])
        for line in files["SHA256SUMS"].decode().splitlines():
            checksum, name = line.split("  ")
            self.assertEqual(checksum, hashlib.sha256(files[name]).hexdigest())
        self.assertEqual(len(files["SHA256SUMS"].splitlines()), len(files) - 1)
        self.assertEqual(members[f"{NAME}/bin/emda-server"][0].mode, 0o755)
        self.assertEqual(members[f"{NAME}/LICENSE"][0].mode, 0o644)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_output_ignores_input_times_and_modes(self):
        self.built()
        first = [(self.output / name).read_bytes() for name in (ARCHIVE, "SHA256SUMS")]
        self.binary.chmod(0o600)
        (self.root / "LICENSE").touch()
        second = self.directory / "again"
        self.assertEqual(self.build(output=second).returncode, 0)
        self.assertEqual(first, [(second / name).read_bytes() for name in (ARCHIVE, "SHA256SUMS")])

    def test_build_rejects_missing_inputs(self):
        for path, message in (
            (self.lock, "Cargo.lock is missing"),
            (self.binary, "binary is missing"),
            (self.metadata, "cargo metadata is missing"),
            (self.root / "LICENSE", "LICENSE is missing"),
            (self.root / "NOTICE", "NOTICE is missing"),
            (self.root / "docs" / "LINUX_RELEASE.md", "LINUX_RELEASE.md is missing"),
            (self.crate / "LICENSE-MIT", "no license file found for dep"),
        ):
            with self.subTest(path=path.name):
                saved = path.read_bytes()
                path.unlink()
                self.assert_rejected(self.build(), message)
                self.assertFalse(self.output.exists())
                path.write_bytes(saved)

    def test_build_rejects_wrong_binaries(self):
        for data, message in (
            (b"", "binary is empty"),
            (b"#!/bin/sh\n" * 10, "not a 64-bit little-endian ELF"),
            (elf(machine=183), "not x86_64"),
            (elf(kind=1), "not an ELF executable"),
        ):
            with self.subTest(message=message):
                self.binary.write_bytes(data)
                self.assert_rejected(self.build(), message)
                self.assertFalse(self.output.exists())

    def test_build_rejects_a_symlinked_binary(self):
        target = self.directory / "real"
        self.binary.rename(target)
        self.binary.symlink_to(target)
        self.assert_rejected(self.build(), "not a regular file")

    def test_build_rejects_wrong_release_identity(self):
        self.assert_rejected(self.build(tag="v0.2.0"), "does not match package version")
        self.assert_rejected(self.build(commit="abc123"), "40-character")
        self.assert_rejected(self.build(epoch="-1"), "out of range")
        self.write_metadata(version="0.2.0")
        self.assert_rejected(self.build(), "does not describe database-engine 0.1.0")
        self.assertFalse(self.output.exists())

    def test_build_refuses_a_used_output_directory(self):
        self.write(self.output / "stale", "old")
        self.assert_rejected(self.build(), "not empty")

    def test_verify_rejects_missing_extra_or_damaged_files(self):
        self.assert_rejected(self.verify(), "artifact directory is missing")
        self.built()
        self.write(self.output / "extra", "x")
        self.assert_rejected(self.verify(), "must contain exactly")
        (self.output / "extra").unlink()
        with (self.output / ARCHIVE).open("ab") as stream:
            stream.write(b"\0")
        self.assert_rejected(self.verify(), "does not match SHA256SUMS")
        (self.output / "SHA256SUMS").unlink()
        self.assert_rejected(self.verify(), "must contain exactly")

    def test_verify_rejects_another_commit_date_or_source(self):
        self.built()
        self.assert_rejected(self.verify(commit="f" * 40), "BUILD-INFO.json does not match")
        self.assert_rejected(self.verify(epoch="1700000001"), "BUILD-INFO.json does not match")
        self.write(self.root / "LICENSE", "different\n")
        self.assert_rejected(self.verify(), "packaged LICENSE differs")

    def test_verify_rejects_repacked_archives_with_valid_outer_checksums(self):
        def alter_binary(members):
            index = next(i for i, (m, _) in enumerate(members) if m.name.endswith("emda-server"))
            members[index] = (members[index][0], elf(payload=b"other"))

        def add_member(members):
            members.append((tarfile.TarInfo(f"{NAME}/../escape"), b"x"))

        def drop_member(members):
            members.pop()

        def change_mode(members):
            members[0][0].mode = 0o4755

        for change, message in (
            (alter_binary, "internal SHA256SUMS"),
            (add_member, "members do not match"),
            (drop_member, "members do not match"),
            (change_mode, "not canonical"),
        ):
            with self.subTest(change=change.__name__):
                self.built()
                self.rewrite(change)
                self.assert_rejected(self.verify(), message)
                for path in self.output.iterdir():
                    path.unlink()


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        text = (REPOSITORY / ".github" / "workflows" / "release.yml").read_text()
        self.verify_job, rest = text.split("\n  attest:\n")
        self.attest_job, self.publish_job = rest.split("\n  publish:\n")
        self.text = text

    def test_qualification_is_main_only_and_never_publishes(self):
        self.assertIn("PACKAGE_TAG: ${{ inputs.candidate_tag || github.ref_name }}", self.verify_job)
        self.assertIn("    if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')",
                      self.publish_job.split("    steps:", 1)[0])
        step = self.verify_job.split("Check build mode and release metadata", 1)[1]
        script = step.split("run: |", 1)[1].split("      - name:", 1)[0]
        tag = "v1.0.0-rc.1"
        for event, ref, version, expected in (
            ("workflow_dispatch", "refs/heads/main", tag, "scripts/check_versions.py --qualification"),
            ("workflow_dispatch", "refs/heads/other", tag, None),
            ("workflow_dispatch", "refs/tags/" + tag, tag, None),
            ("workflow_dispatch", "refs/heads/main", "v1.0.0", None),
            ("workflow_dispatch", "refs/heads/main", "v1.0.0-rc.0", None),
            ("push", "refs/heads/main", tag, None),
            ("push", "refs/tags/v1.0.0", tag, None),
            ("push", "refs/tags/" + tag, tag, "scripts/check_versions.py"),
            ("push", "refs/tags/v1.0.0", "v1.0.0", "scripts/check_versions.py"),
        ):
            with self.subTest(event=event, ref=ref, version=version):
                result = subprocess.run(["bash", "-c", 'python3() { echo "$*"; }\n' + script],
                                        env=dict(GITHUB_EVENT_NAME=event, GITHUB_REF=ref, PACKAGE_TAG=version),
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, expected is not None)
                self.assertEqual(result.stdout.strip(), expected or "")

    def test_only_the_publish_job_can_write_contents(self):
        self.assertEqual(self.text.count("contents: write"), 1)
        self.assertIn("contents: write", self.publish_job)
        self.assertEqual(self.verify_job.count("github.token"), 1)
        self.assertIn("actions: read", self.verify_job)
        self.assertIn('python3 scripts/check_release_ci.py "$GITHUB_SHA" "$GITHUB_REPOSITORY"', self.verify_job)
        self.assertNotIn("github.token", self.verify_job.split("\n  verify:\n", 1)[1])
        self.assertNotIn("secrets.", self.text)
        checkouts = self.text.split("uses: actions/checkout@")[1:]
        self.assertEqual(len(checkouts), 3)
        for checkout in checkouts:
            self.assertIn("persist-credentials: false", checkout.split("\n      - ", 1)[0])
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" refs/remotes/origin/main', self.verify_job)
        self.assertIn("fetch-depth: 0", self.verify_job)
        self.assertIn("needs: [verify, production-msrv]", self.attest_job)
        self.assertIn("needs: attest", self.publish_job)
        self.assertIn("attestations: read", self.publish_job)

    def test_only_the_isolated_attest_job_can_sign_the_two_tested_assets(self):
        for permission in ("id-token: write", "attestations: write"):
            self.assertEqual(self.text.count(permission), 1)
            self.assertIn(permission, self.attest_job)
        self.assertNotIn("actions/checkout", self.attest_job)
        self.assertNotIn("contents:", self.attest_job)
        self.assertIn('test "$(git rev-parse HEAD)" = "$GITHUB_SHA"', self.verify_job)
        steps = ("actions/download-artifact@", 'sha256sum "$archive" | cmp - SHA256SUMS',
                 "actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6")
        positions = [self.attest_job.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))
        subjects = self.attest_job.split("subject-path: |", 1)[1].split("create-storage-record:", 1)[0]
        self.assertEqual([line.strip() for line in subjects.strip().splitlines()], [
            "${{ runner.temp }}/linux-release/${{ steps.package.outputs.archive }}",
            "${{ runner.temp }}/linux-release/SHA256SUMS",
        ])
        self.assertIn("create-storage-record: false", self.attest_job)
        for job in (self.verify_job, self.attest_job, self.publish_job):
            self.assertIn("name: linux-x86_64-release", job)

    @unittest.skipUnless(shutil.which("sha256sum"), "requires the Linux checksum tool")
    def test_attest_requires_the_exact_archive_checksum(self):
        step = self.attest_job.split("id: package", 1)[1].split("\n      - name:", 1)[0]
        script = step.split("run: |", 1)[1]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            archive = Path(directory) / ARCHIVE
            archive.write_bytes(b"tested")
            line = f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {ARCHIVE}\n"
            env = dict(PACKAGE_TAG="v0.1.0", GITHUB_OUTPUT=str(output),
                       PATH=f"{Path(shutil.which('sha256sum')).parent}:/usr/bin:/bin")
            for contents, checksum in [(b"tested", line), (b"changed", line), (b"tested", line * 2)]:
                with self.subTest(contents=contents, checksum=checksum):
                    archive.write_bytes(contents)
                    (Path(directory) / "SHA256SUMS").write_text(checksum)
                    output.write_text("")
                    result = subprocess.run(["bash", "-c", script], env=env, cwd=directory,
                                            capture_output=True, text=True, check=False)
                    if contents == b"tested" and checksum == line:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(output.read_text(), f"archive={ARCHIVE}\n")
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(output.read_text(), "")

    def test_actions_are_pinned_to_commits(self):
        uses = re.findall(r"uses: (\S+)", self.text)
        self.assertTrue(uses)
        for action in uses:
            self.assertRegex(action, r"@[0-9a-f]{40}$")

    def test_publish_verifies_before_creating_and_never_builds(self):
        steps = ("actions/download-artifact@", "package_linux_release.py verify",
                 "gh attestation verify", "gh api", "gh release create")
        positions = [self.publish_job.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("cargo", self.publish_job)

    def test_provenance_gate_fails_closed_before_release(self):
        step = self.publish_job.split("Verify signed provenance", 1)[1].split("\n      - name:", 1)[0]
        script = step.split("run: |", 1)[1]
        for flag in ('--repo "$GITHUB_REPOSITORY"',
                     '--signer-workflow "$GITHUB_REPOSITORY/.github/workflows/release.yml"',
                     '--source-ref "$GITHUB_REF"', '--source-digest "$GITHUB_SHA"',
                     '--signer-digest "$GITHUB_SHA"', '--deny-self-hosted-runners',
                     '--predicate-type https://slsa.dev/provenance/v1'):
            self.assertIn(flag, script)
        # Execute the workflow shell offline. Neither git nor gh leaves this process.
        mocks = """
git() { echo "$CHECKOUT"; }
gh() {
  if [[ "$1" == api ]]; then
    [[ "$2" == "repos/$GITHUB_REPOSITORY/commits/refs%2Ftags%2F$GITHUB_REF_NAME" ]] || return 1
    echo "$TAG_COMMIT"
  else
    [[ "$1 $2" == "attestation verify" ]] || return 1
    echo "$3"
    [[ "$3" != "$REJECT" ]]
  fi
}
"""
        env = dict(GITHUB_SHA=COMMIT, CHECKOUT=COMMIT, TAG_COMMIT=COMMIT,
                   GITHUB_REF="refs/tags/v0.1.0", GITHUB_REF_NAME="v0.1.0",
                   GITHUB_WORKSPACE=".", GITHUB_REPOSITORY="owner/repo", REJECT="")
        for change in ({}, {"REJECT": ARCHIVE}, {"REJECT": "SHA256SUMS"},
                       {"CHECKOUT": "bad"}, {"TAG_COMMIT": "moved"},
                       {"GITHUB_REF": "refs/heads/v0.1.0"}):
            with self.subTest(change=change):
                result = subprocess.run(["bash", "-c", mocks + script], env=env | change,
                                        capture_output=True, text=True, check=False)
                if change:
                    self.assertNotEqual(result.returncode, 0)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines(), [ARCHIVE, "SHA256SUMS"])

    def test_packaged_tls_requires_complete_modules_and_rejects_skips(self):
        # Run the real gate in isolation with a tiny substitute for the live tests.
        for kind in ("passed", "skipped", "missing"):
            with self.subTest(kind=kind):
                program = """
import sys
import unittest
from types import ModuleType
from scripts import check_packaged_tls as gate

class Example(unittest.TestCase):
    @unittest.skipIf(sys.argv[1] == "skipped", "fixture unavailable")
    def test_listener(self):
        pass

sys.modules["empty_suite"] = ModuleType("empty_suite")
gate.MODULES = ("__main__", "empty_suite") if sys.argv[1] == "missing" else ("__main__",)
raise SystemExit(gate.main())
"""
                result = subprocess.run(
                    [sys.executable, "-B", "-c", program, kind], cwd=REPOSITORY,
                    env={"EMDA_SERVER": sys.executable}, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, int(kind != "passed"), result.stderr)
                if kind == "skipped":
                    self.assertIn("fixture unavailable", result.stderr)
                if kind == "missing":
                    self.assertIn("Missing mandatory TLS tests", result.stderr)

    def test_packaged_sdk_requires_atomic_tests_and_discovers_new_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            program = """
from pathlib import Path
import sys
from scripts import check_packaged_sdk as gate
gate.SDK = Path(sys.argv[1])
assert {"test_atomic_kv", "test_kv_put_many"} <= gate.REQUIRED
gate.REQUIRED = {"test_atomic_kv", "test_kv_put_many"}
raise SystemExit(gate.main())
"""
            example = """import unittest
class Case(unittest.TestCase):
    def test_example(self):
        pass
"""
            (root / "test_kv_put_many.py").write_text(example)
            for case in ("absent", "empty", "passed", "added_skip", "added_failure", "no_server"):
                with self.subTest(case=case):
                    if case != "absent":
                        (root / "test_atomic_kv.py").write_text("" if case == "empty" else example)
                    body = {"added_skip": 'self.skipTest("missing fixture")',
                            "added_failure": "self.fail()"}.get(case, "pass")
                    (root / "test_future.py").write_text(example.replace("pass", body))
                    result = subprocess.run(
                        [sys.executable, "-B", "-c", program, tmp], cwd=REPOSITORY,
                        env={} if case == "no_server" else {"EMDA_SERVER": sys.executable},
                        capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, int(case != "passed"), result.stderr)
                    if case == "passed":
                        self.assertIn("Ran 3 tests", result.stderr)
                    if case == "added_skip":
                        self.assertIn("missing fixture", result.stderr)

    def test_tls_runs_on_extracted_server_before_upload(self):
        packaging = self.verify_job.split("Package Linux x86_64 release", 1)[1]
        self.assertIn("cargo +stable build --release --locked --features server,packed-sql --example tls_identity_client --example kv_upgrade_client", self.verify_job)
        steps = ("scripts/dependency_review.py --tag", '> "$RUNNER_TEMP/release-dependencies.json"', "tar -xzf", 'export EMDA_SERVER="$unpack/$package/bin/emda-server"',
                 'cmp target/release/emda-server "$EMDA_SERVER"',
                 "python -B -m scripts.tests.test_sql_scope_load",
                 "for phase in create verify",
                 '"$phase" "$EMDA_SERVER" "$restore/archives" "$restore/key"',
                 "(cd sdk/node && npm test)",
                 "for baseline in",
                 "0.8.0=625c1c184c4b18e1a4b49784ede1964fdbbb4ef43c4e007c322a53c2bfdcd094",
                 "0.9.0=c21be91bf1ee379a6e5c6b906cccbeeb3dbd4ee42ee14010ca44e32370f09a53",
                 '| sha256sum -c -',
                 'tar -xzf "$archive"', 'export EMDA_RELEASED_SERVER=',
                 "git fetch --no-tags --depth=1", 'git rev-parse --verify "$ref^{commit}"',
                 "scripts/check_packaged_recovery.py", "scripts/sdk_upgrade_matrix.py",
                 '"$EMDA_RELEASED_SERVER" "$EMDA_SERVER" --released-version "$version"',
                 "--rust-client target/release/examples/kv_upgrade_client",
                 'create "$EMDA_RELEASED_SERVER" "$restore/$version" "$restore/$version-key"',
                 'verify "$EMDA_SERVER" "$restore/$version" "$restore/$version-key"',
                 "python -B -m scripts.check_packaged_sdk",
                 "docker run --rm --network=none", '-v "$EMDA_SERVER:/server:ro"',
                 '-v "$GITHUB_WORKSPACE/target/release/examples/tls_identity_client:/rust-client:ro"',
                 '-v "$(command -v node):/node:ro"', '-v "$GITHUB_WORKSPACE/sdk/node:/repo/sdk/node:ro"',
                 "sh -ec '", "EMDA_SERVER=/server python -B scripts/benchmarks/tls_identity_pilot.py",
                 "--openssl /usr/bin/openssl --management --harbor --require-ml-dsa --node /node --rust-client /rust-client --worker-crl",
                 "EMDA_SERVER=/server python -B -W error -m scripts.check_packaged_tls",
                 "EMDA_SERVER=/server python -B scripts/benchmarks/tls_chain_rotation.py --openssl /usr/bin/openssl --node /node --rust-client /rust-client",
                 "EMDA_SERVER=/server python -B scripts/benchmarks/tls_management_rotation.py --openssl /usr/bin/openssl",
                 "scripts/harbor_transfer_drill.py /server --tenants 8",
                 "actions/upload-artifact@", "name: linux-x86_64-release", "name: release-dependencies",
                 "path: ${{ runner.temp }}/release-dependencies.json")
        positions = [packaging.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))

    @unittest.skipUnless(shutil.which("sha256sum"), "requires the Linux checksum tool")
    def test_released_archive_upgrade_gate(self):
        step = self.verify_job.split("Exercise the packaged server over TLS", 1)[1]
        sdk_command = "          uv run --managed-python --no-project --python 3.15 python -B -m scripts.check_packaged_sdk"
        gate = step[step.index("          candidate_version="):step.index(sdk_command)]
        mocks = r"""
curl() {
  printf 'download %s\n' "$version"
  [[ "$4" == "https://github.com/Eta06/EMDA-DB/releases/download/v$version/${archive##*/}" ]] || return 1
  cp "$FIXTURES/${archive##*/}" "$6"
}
git() {
  case "$1" in
    fetch)
      printf 'fetch %s\n' "$version"
      [[ "$*" == "fetch --no-tags --depth=1 --filter=blob:limit=65536 origin $ref:$ref" ]]
      ;;
    rev-parse)
      [[ "$*" == "rev-parse --verify $ref^{commit}" ]] || return 1
      if [[ "$version" != "$MOVED_TAG" ]]; then
        printf '%s\n' "$ARCHIVE_COMMIT"
      else
        printf '%040d\n' 0
      fi
      ;;
    *) return 1 ;;
  esac
}
uv() {
  [[ -x "$EMDA_RELEASED_SERVER" ]] || return 1
  shift 7
  printf 'drill %s %s\n' "$version" "$*"
}
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            unpack = root / "unpack"
            unpack.mkdir()
            restore = root / "restore"
            candidate = root / "candidate"

            def trace(version):
                old = unpack / f"emda-db-{version}-x86_64-unknown-linux-gnu/bin/emda-server"
                backup = f"{restore / version} {restore / (version + '-key')}"
                return [
                    f"download {version}", f"fetch {version}",
                    f"drill {version} scripts/check_packaged_recovery.py",
                    f"drill {version} scripts/sdk_upgrade_matrix.py {old} {candidate} --released-version {version} --rust-client target/release/examples/kv_upgrade_client",
                    f"drill {version} scripts/cross_host_restore.py create {old} {backup}",
                    f"drill {version} scripts/cross_host_restore.py verify {candidate} {backup}",
                ]

            digests = {}
            for version in ("0.8.0", "0.9.0"):
                package = f"emda-db-{version}-x86_64-unknown-linux-gnu"
                archive = root / f"{package}.tar.gz"
                with tarfile.open(archive, "w:gz") as fixture:
                    for name, data, mode in [
                        ("bin/emda-server", version.encode(), 0o755),
                        ("BUILD-INFO.json", json.dumps({"commit": COMMIT}).encode(), 0o644),
                    ]:
                        member = tarfile.TarInfo(f"{package}/{name}")
                        member.size = len(data)
                        member.mode = mode
                        fixture.addfile(member, io.BytesIO(data))
                digests[version] = hashlib.sha256(archive.read_bytes()).hexdigest()
                gate, count = re.subn(rf'(?<="{re.escape(version)}=)[^"]+', digests[version], gate)
                self.assertEqual(count, 1)
            env = dict(PATH=f"{Path(shutil.which('sha256sum')).parent}:{Path(sys.executable).parent}:/usr/bin:/bin",
                       FIXTURES=str(root), EMDA_SERVER=str(candidate), MOVED_TAG="", ARCHIVE_COMMIT=COMMIT)
            variables = 'unpack="$FIXTURES/unpack"\nrestore="$FIXTURES/restore"\n'
            v08, v09 = trace("0.8.0"), trace("0.9.0")
            pin09 = digests["0.9.0"]
            for tag, pin, moved, passes, expected, error in [
                ("v0.8.0", pin09, "", True, [], ""),
                ("v0.9.0-rc.1", "UNPINNED", "", True, v08, ""),
                ("v0.9.0", "UNPINNED", "", True, v08, ""),
                ("v0.9.1-rc.1", pin09, "", True, v08 + v09, ""),
                ("v1.0.0-rc.1", pin09, "", True, v08 + v09, ""),
                ("v0.10.0-rc.1", pin09, "", True, v08 + v09, ""),
                ("v0.10.0-rc.1", "UNPINNED", "", False, v08, "Expected a pinned SHA-256"),
                ("v0.10.0-rc.1", "0" * 64, "", False, v08 + v09[:1], ""),
                ("v0.10.0-rc.1", pin09, "0.9.0", False, v08 + v09[:2], "does not match the verified archive"),
            ]:
                with self.subTest(tag=tag, pin=pin, moved=moved):
                    result = subprocess.run(
                        ["bash", "-euo", "pipefail", "-c", mocks + variables + gate.replace(pin09, pin)],
                        env=env | {"PACKAGE_TAG": tag, "MOVED_TAG": moved},
                        capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(result.returncode == 0, passes, result.stdout + result.stderr)
                    if error:
                        self.assertIn(error, result.stderr)
                    calls = [line for line in result.stdout.splitlines()
                             if line.startswith(("download ", "fetch ", "drill "))]
                    self.assertEqual(calls, expected)

    def test_built_features_match_the_recorded_metadata(self):
        source = SCRIPT.read_text()
        recorded = json.loads(re.search(r"^FEATURES = (\[.*\])$", source, re.MULTILINE).group(1))
        packaging = self.verify_job[self.verify_job.index("Build and verify the release server"):]
        used = re.findall(r"--features (\S+)", packaging)
        self.assertEqual(len(used), 4)
        for features in used:
            self.assertEqual(sorted(features.split(",")), recorded)


if __name__ == "__main__":
    unittest.main()
