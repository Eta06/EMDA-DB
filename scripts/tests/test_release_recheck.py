"""Run the last release step offline for new and previously published tags."""

import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/release.yml"
MOCK = r'''
gh() {
  echo "$1 $2" >&2
  case "$1 $2" in
    "api --paginate")
      [[ "$3" == "repos/$GITHUB_REPOSITORY/releases?per_page=100" && "$4" == --jq && "$5" == '.[].tag_name' ]] || return 1
      [[ "$ERROR" != lookup ]] || return 1
      printf '%s\n' "$TAGS"
      ;;
    "release create")
      [[ "$*" == "release create $GITHUB_REF_NAME --verify-tag --title $GITHUB_REF_NAME --notes-file $RUNNER_TEMP/release-notes.md --prerelease=$EXPECTED $RUNNER_TEMP/linux-release/$ARCHIVE $RUNNER_TEMP/linux-release/SHA256SUMS" ]] || return 1
      [[ "$ERROR" != create ]] || return 1
      ;;
    "release view")
      [[ "$3" == "$GITHUB_REF_NAME" && "$4" == --json && "$5" == tagName,isDraft,isPrerelease ]] || return 1
      [[ "$6" == --jq && "$7" == '[.tagName, .isDraft, .isPrerelease] | @tsv' ]] || return 1
      [[ "$ERROR" != view ]] || return 1
      printf '%s\n' "$METADATA"
      ;;
    "release download")
      [[ "$3" == "$GITHUB_REF_NAME" && "$4" == --dir && -d "$5" && -z "$(ls -A "$5")" ]] || return 1
      [[ "$6 $7 $8 $9" == "--pattern $ARCHIVE --pattern SHA256SUMS" ]] || return 1
      cp "$RUNNER_TEMP/remote/"* "$5/"
      [[ "$ERROR" != download ]] || return 1
      ;;
    *) exit 90 ;;
  esac
}
'''


class ReleaseRecheck(unittest.TestCase):
    def exercise(self, *, existing=True, tag="v1.0.0-rc.1", metadata=None, missing=None,
                 changed=None, error=""):
        step = WORKFLOW.read_text().split("Publish without replacing an existing release", 1)[1]
        script = step.split("run: |", 1)[1]
        archive = f"emda-db-{tag[1:]}-x86_64-unknown-linux-gnu.tar.gz"
        expected = "true" if "-" in tag else "false"
        with tempfile.TemporaryDirectory() as temp:
            for directory in ("linux-release", "remote"):
                root = Path(temp) / directory
                root.mkdir()
                data = b"server"
                if directory == "remote" and changed == "both":
                    data = b"other server"
                checksum = f"{hashlib.sha256(data).hexdigest()}  {archive}\n"
                if directory == "remote" and changed == "archive":
                    data = b"other server"
                if directory == "remote" and changed == "checksum":
                    checksum += "\n"
                if directory != "remote" or missing != "archive":
                    (root / archive).write_bytes(data)
                if directory != "remote" or missing != "checksum":
                    (root / "SHA256SUMS").write_text(checksum)
            env = dict(RUNNER_TEMP=temp, TMPDIR=temp, GITHUB_REF_NAME=tag, GITHUB_REPOSITORY="owner/repo",
                       TAGS=f"v0.9.0\n{tag}0" + (f"\n{tag}" if existing else ""),
                       METADATA=metadata if metadata is not None else f"{tag}\tfalse\t{expected}",
                       ARCHIVE=archive, EXPECTED=expected, ERROR=error)
            result = subprocess.run(["bash", "-c", MOCK + script], env=env, cwd=temp,
                                    capture_output=True, text=True)
            self.assertEqual(sorted(p.name for p in Path(temp).iterdir()), ["linux-release", "remote"])
        calls = [line for line in result.stderr.splitlines() if line.startswith(("api ", "release "))]
        wanted = ["api --paginate"]
        if error != "lookup":
            if not existing:
                wanted.append("release create")
            if error != "create":
                wanted.append("release view")
                if metadata is None and error != "view":
                    wanted.append("release download")
        self.assertEqual(calls, wanted, result.stderr)
        self.assertEqual(result.returncode == 0, not (error or metadata is not None or missing or changed),
                         result.stderr)

    def test_new_and_existing_final_and_prerelease(self):
        for existing in (True, False):
            for tag in ("v1.0.0", "v1.0.0-rc.1"):
                with self.subTest(existing=existing, tag=tag):
                    self.exercise(existing=existing, tag=tag)

    def test_wrong_tag_draft_or_prerelease_status(self):
        for existing in (True, False):
            for metadata in ("v0.9.0\tfalse\ttrue", "v1.0.0-rc.1\ttrue\ttrue",
                             "v1.0.0-rc.1\tfalse\tfalse", ""):
                with self.subTest(existing=existing, metadata=metadata):
                    self.exercise(existing=existing, metadata=metadata)

    def test_incomplete_or_changed_downloads(self):
        for existing in (True, False):
            self.exercise(existing=existing, changed="both")
            for asset in ("archive", "checksum"):
                with self.subTest(existing=existing, asset=asset):
                    self.exercise(existing=existing, missing=asset)
                    self.exercise(existing=existing, changed=asset)

    def test_cli_errors_stop_the_step(self):
        for error in ("lookup", "create", "view", "download"):
            with self.subTest(error=error):
                self.exercise(existing=False, error=error)
