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

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def write_metadata(self, version="0.1.0"):
        def package(key, name, release, manifest):
            return {"id": key, "name": name, "version": release, "license": "MIT",
                    "license_file": None, "manifest_path": str(manifest)}

        def node(key, *deps):
            return {"id": key, "deps": [{"pkg": pkg, "dep_kinds": [{"kind": kind}]} for pkg, kind in deps]}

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
            env = dict(GITHUB_REF_NAME="v0.1.0", GITHUB_OUTPUT=str(output),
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

    def test_tls_runs_on_extracted_server_before_upload(self):
        packaging = self.verify_job.split("Package Linux x86_64 release", 1)[1]
        steps = ("tar -xzf", 'export EMDA_SERVER="$unpack/$package/bin/emda-server"',
                 'cmp target/release/emda-server "$EMDA_SERVER"',
                 '625c1c184c4b18e1a4b49784ede1964fdbbb4ef43c4e007c322a53c2bfdcd094  $unpack/previous.tar.gz" | sha256sum -c -',
                 'tar -xzf "$unpack/previous.tar.gz"', 'export EMDA_RELEASED_SERVER=',
                 "scripts/check_packaged_recovery.py", "for phase in create verify",
                 "scripts/cross_host_restore.py", '"$phase" "$EMDA_SERVER" "$restore/archives" "$restore/key"',
                 "git fetch --no-tags --depth=1", "scripts/sdk_upgrade_matrix.py",
                 '"$EMDA_RELEASED_SERVER" "$EMDA_SERVER" --released-version 0.8.0',
                 'create "$EMDA_RELEASED_SERVER" "$restore/old" "$restore/old-key"',
                 'verify "$EMDA_SERVER" "$restore/old" "$restore/old-key"',
                 "test_emda_db.ClientTest.test_ordinary_and_economy_documents_idle_wake_reclaim_and_restart",
                 "docker run --rm --network=none", '-v "$EMDA_SERVER:/server:ro"',
                 "scripts/harbor_transfer_drill.py /server --tenants 8",
                 "actions/upload-artifact@")
        positions = [packaging.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))

    def test_built_features_match_the_recorded_metadata(self):
        source = SCRIPT.read_text()
        recorded = json.loads(re.search(r"^FEATURES = (\[.*\])$", source, re.MULTILINE).group(1))
        packaging = self.verify_job[self.verify_job.index("Build and verify the release server"):]
        used = re.findall(r"--features (\S+)", packaging)
        self.assertEqual(len(used), 3)
        for features in used:
            self.assertEqual(sorted(features.split(",")), recorded)


if __name__ == "__main__":
    unittest.main()
