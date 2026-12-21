#!/usr/bin/env python3
"""Package and verify the deterministic portable offline Harbor Web zip archive.

Produces a self-contained offline zip for Windows, macOS, and Linux browsers
with all local runtime assets, first-party and third-party legal notices,
offline usage instructions, and SHA-256 checksums. Uses Python 3.11+ stdlib
only and works completely offline without git or network access.
"""

import argparse
import hashlib
from html.parser import HTMLParser
import io
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parent.parent
CHECKSUMS = "SHA256SUMS"
README_MEMBER = "README.md"
LICENSE_MEMBER = "LICENSE"
NOTICE_MEMBER = "NOTICE"
THIRD_PARTY_MEMBER = "assets/LICENSES.txt"

HARBOR_FILES = {
    "index.html": "apps/harbor/index.html",
    "theme.js": "apps/harbor/theme.js",
    "schema.js": "apps/harbor/schema.js",
    "assets/harbor.css": "apps/harbor/assets/harbor.css",
    "assets/harbor.js": "apps/harbor/assets/harbor.js",
    THIRD_PARTY_MEMBER: "apps/harbor/assets/LICENSES.txt",
}
LEGAL_FILES = {
    LICENSE_MEMBER: "LICENSE",
    NOTICE_MEMBER: "NOTICE",
}
SOURCE_FILES = {**HARBOR_FILES, **LEGAL_FILES}
REQUIRED_HTML_REFS = frozenset({
    "assets/harbor.css",
    "theme.js",
    "schema.js",
    "assets/harbor.js",
})

SPDX_LICENSE_LINE = "SPDX-License-Identifier: LicenseRef-EMDA-DB-1.0"
FORBIDDEN_SAMPLE_TOKENS = (
    "HarborSampleData",
    "SAMPLE_PROJECTS",
    "sample-data.js",
)
FORBIDDEN_NETWORK_API = re.compile(
    r"\b(fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon)\b"
)
HTTP_URL_PATTERN = re.compile(r"https?://", re.IGNORECASE)
URI_SCHEME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
CSS_URL_PATTERN = re.compile(r"url\(\s*([^)]*)\s*\)", re.IGNORECASE)
CSS_IMPORT_PATTERN = re.compile(r"@import\b", re.IGNORECASE)
NUMBER = r"(?:0|[1-9][0-9]*)"
VERSION_PATTERN = re.compile(
    rf"^{NUMBER}\.{NUMBER}\.{NUMBER}(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

FIXED_ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
ZIP_REGULAR_FILE_ATTR = (stat.S_IFREG | 0o644) << 16


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def checksum_lines(files: dict[str, bytes]) -> bytes:
    return "".join(f"{digest(files[name])}  {name}\n" for name in sorted(files)).encode("utf-8")


def read_repo_file(root: Path, relative: str, label: str) -> bytes:
    current = root
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"{label} traverses a symlink: {current}")
    if not current.is_file():
        raise ValueError(f"{label} is missing or is not a regular file: {current}")
    data = current.read_bytes()
    if not data:
        raise ValueError(f"{label} is empty: {current}")
    return data


def read_regular_file(path: Path, label: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{label} is missing or is not a regular file: {path}")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"{label} is empty: {path}")
    return data


def read_cargo_version(root: Path) -> str:
    raw = read_repo_file(root, "Cargo.toml", "Cargo.toml")
    manifest = tomllib.loads(raw.decode("utf-8"))
    version = manifest["package"]["version"]
    if not isinstance(version, str):
        raise ValueError("Cargo.toml [package].version must be a string")
    match = VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise ValueError(f"invalid Cargo.toml version: {version!r}")
    suffix = match.group(1)
    if suffix and any(
        part.isascii() and part.isdigit() and len(part) > 1 and part[0] == "0"
        for part in suffix.split(".")
    ):
        raise ValueError(f"numeric prerelease identifiers must not have leading zeroes: {version!r}")
    return version


def package_name(version: str) -> str:
    return f"emda-harbor-web-{version}"


def archive_filename(version: str) -> str:
    return f"{package_name(version)}.zip"


class _OfflineHtmlInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.csp_values: list[str] = []
        self.local_refs: set[str] = set()
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_name = tag.lower()
        attr_map = {name.lower(): (value or "") for name, value in attrs}

        if tag_name == "meta" and attr_map.get("http-equiv", "").strip().lower() == "content-security-policy":
            self.csp_values.append(attr_map.get("content", ""))

        if tag_name == "script" and attr_map.get("type", "").strip().lower() == "module":
            self.errors.append("index.html must not use type=\"module\" scripts (breaks file:// loading)")

        for attr_name in ("src", "href"):
            if attr_name not in attr_map:
                continue
            ref = attr_map[attr_name].strip()
            if not ref or ref.startswith("#"):
                continue
            if ref.lower().startswith("data:"):
                cleaned = ref.replace("http://www.w3.org/2000/svg", "")
                if HTTP_URL_PATTERN.search(cleaned):
                    self.errors.append(f"index.html data URI contains an external URL in {attr_name}")
                continue
            if ref.startswith("//") or URI_SCHEME_PATTERN.match(ref):
                self.errors.append(f"index.html contains a non-local URL in {attr_name}: {ref!r}")
                continue
            if ref.startswith("/") or "\\" in ref:
                self.errors.append(f"index.html contains a non-portable path in {attr_name}: {ref!r}")
                continue
            path_part = ref.split("?", 1)[0].split("#", 1)[0]
            parts = PurePosixPath(path_part).parts
            if not parts or ".." in parts:
                self.errors.append(f"index.html contains an invalid relative path in {attr_name}: {ref!r}")
                continue
            normalized = PurePosixPath(*parts).as_posix()
            self.local_refs.add(normalized)


def _has_strict_offline_csp(csp_values: list[str]) -> bool:
    for policy in csp_values:
        directives = [part.strip() for part in policy.split(";") if part.strip()]
        connect_directives = [
            tokens for directive in directives
            if (tokens := directive.split()) and tokens[0].lower() == "connect-src"
        ]
        if connect_directives and all(tokens[1:] == ["'none'"] for tokens in connect_directives):
            return True
    return False


def validate_offline_assets(files: dict[str, bytes]) -> None:
    html_text = files["index.html"].decode("utf-8")
    inspector = _OfflineHtmlInspector()
    inspector.feed(html_text)
    inspector.close()
    if inspector.errors:
        raise ValueError("; ".join(inspector.errors))
    if not _has_strict_offline_csp(inspector.csp_values):
        raise ValueError("index.html must declare a Content-Security-Policy with connect-src 'none'")
    if "live.js" in inspector.local_refs:
        raise ValueError("index.html must not reference live.js in the offline package")

    missing_required = sorted(REQUIRED_HTML_REFS - inspector.local_refs)
    if missing_required:
        raise ValueError(f"index.html is missing required local asset references: {', '.join(missing_required)}")

    unresolved = sorted(inspector.local_refs - set(files))
    if unresolved:
        raise ValueError(f"index.html references unpackaged local asset(s): {', '.join(unresolved)}")

    css_text = files["assets/harbor.css"].decode("utf-8")
    if "geist.woff2" in css_text:
        raise ValueError("assets/harbor.css contains an un-inlined geist.woff2 font reference")
    if CSS_IMPORT_PATTERN.search(css_text):
        raise ValueError("assets/harbor.css must not use @import rules")
    for match in CSS_URL_PATTERN.finditer(css_text):
        raw_url = match.group(1).strip().strip("\"'").strip()
        if not raw_url:
            continue
        if not (raw_url.lower().startswith("data:") or raw_url.startswith("#")):
            raise ValueError(f"assets/harbor.css contains a non-inlined url(): {raw_url[:64]!r}")

    for member in ("index.html", "theme.js", "schema.js", "assets/harbor.js", "assets/harbor.css"):
        text = files[member].decode("utf-8")
        for token in FORBIDDEN_SAMPLE_TOKENS:
            if token in text:
                raise ValueError(f"{member} contains forbidden sample-mode token: {token}")

    for member in ("theme.js", "schema.js"):
        text = files[member].decode("utf-8")
        if FORBIDDEN_NETWORK_API.search(text):
            raise ValueError(f"{member} must not reference network APIs in the offline package")
        if HTTP_URL_PATTERN.search(text):
            raise ValueError(f"{member} must not contain external HTTP(S) URLs")

    license_text = files[LICENSE_MEMBER].decode("utf-8")
    if SPDX_LICENSE_LINE not in license_text.splitlines():
        raise ValueError(f"{LICENSE_MEMBER} is missing {SPDX_LICENSE_LINE}")
    files[NOTICE_MEMBER].decode("utf-8")
    files[THIRD_PARTY_MEMBER].decode("utf-8")


def render_offline_readme(version: str) -> bytes:
    prefix = package_name(version)
    archive = archive_filename(version)
    text = f"""# EMDA Harbor Web {version} — Portable Offline Console

This portable archive packages Harbor Web for completely offline inspection and
comparison of `emda-server` project usage snapshots in Windows, macOS, and Linux
browsers. No build step, local web server, runtime install, or network access is
required.

## Contents

| Path | Purpose |
| --- | --- |
| `index.html` | Offline browser entry point (`file://`, strict `connect-src 'none'` CSP) |
| `theme.js` | Pre-paint theme loader (System, Light, Dark) |
| `schema.js` | Strict `emda-server` `project_usage` validator and secret-key filter |
| `assets/harbor.js` | Bundled Harbor Web application (classic IIFE script for `file://`) |
| `assets/harbor.css` | Bundled stylesheet with the Geist font embedded as a data URI |
| `assets/LICENSES.txt` | Third-party license texts and notices for bundled frontend libraries and font |
| `LICENSE` | EMDA-DB License 1.0 (`LicenseRef-EMDA-DB-1.0`), including Section 10 |
| `NOTICE` | EMDA copyright, attribution, and trademark notices |
| `README.md` | These offline instructions |
| `SHA256SUMS` | SHA-256 checksums for every other file in this extracted directory |

## Verify checksums offline

Before opening the console, verify the archive checksum against the sibling
`SHA256SUMS` file, extract the archive, and verify the internal `SHA256SUMS`
inside `{prefix}/`.

### Windows (PowerShell)

```powershell
# Verify the downloaded zip in the download directory
Get-Content SHA256SUMS | ForEach-Object {{
  $expected, $path = $_ -split '  ', 2
  $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
  if ($actual -ne $expected) {{ throw "Checksum mismatch: $path" }}
}}

# Extract the full archive and verify every extracted file
Expand-Archive -Path {archive} -DestinationPath .
Set-Location {prefix}
Get-Content SHA256SUMS | ForEach-Object {{
  $expected, $path = $_ -split '  ', 2
  $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
  if ($actual -ne $expected) {{ throw "Checksum mismatch: $path" }}
}}
```

### macOS (Terminal)

```sh
shasum -a 256 -c SHA256SUMS
unzip {archive}
(cd {prefix} && shasum -a 256 -c SHA256SUMS)
```

### Linux (Terminal)

```sh
sha256sum -c SHA256SUMS
unzip {archive}
(cd {prefix} && sha256sum -c SHA256SUMS)
```

## Open offline in a browser

Always extract the entire zip archive to a local folder before opening
`index.html`. Opening `index.html` directly from inside a zip preview window
prevents the browser from loading `theme.js`, `schema.js`, and `assets/`.

- **Windows**: Extract `{archive}` (File Explorer **Extract All...** or `Expand-Archive`), then open `{prefix}\\index.html` in Edge, Chrome, or Firefox.
- **macOS**: Extract `{archive}` (Finder double-click or `unzip`), then open `{prefix}/index.html` in Safari, Chrome, or Firefox (`open {prefix}/index.html`).
- **Linux**: Extract `{archive}` (`unzip`), then open `{prefix}/index.html` in Chrome, Chromium, or Firefox (`xdg-open {prefix}/index.html`).

Supported browser baselines: Chrome 111+, Edge 111+, Firefox 115+, and Safari 16.4+.

## Importing and comparing usage snapshots

Harbor Web ships with real data support only; there is no bundled sample mode or
placeholder project data.

1. Export one or more `.json` usage snapshots from `emda-server` using
   `scripts/export_project_usage.py`, `client.project_usage()` (Python), or
   `client.projectUsage()` (Node.js).
2. Drag and drop `.json` files onto the onboarding screen or project list, or
   select them with **Import** / **Choose JSON files**. Close any open project
   detail sheet before dropping files.
3. Accepted JSON shapes:
   - Direct `Usage` object (project name derived from the filename)
   - Protocol response envelope (`{{"ok": true, "result": <Usage>}}`)
   - Multi-project snapshot bundle (`{{"projects": [{{"project": "...", "captured_at": "...", "usage": ...}}]}}`)
4. To compare two snapshots of the same project, export both as bundles and
   import the earlier file first, then the later file.

### Keyboard shortcuts and appearance

- Select **System**, **Light**, or **Dark** in the appearance menu.
- `/` (from the project list): focus the project search field.
- `Up` / `Down` / `Home` / `End`: move through the project list.
- `Enter`: open the focused project.
- `Esc`: close a panel or menu, clear search, dismiss notifications, or reset filters.

## Offline privacy and security

- **Zero network activity**: `index.html` enforces `connect-src 'none'` via
  Content Security Policy. All scripts, styles, and the Geist font are local.
- **Memory-only project data**: Imported snapshots stay in tab memory only and
  are cleared with **Clear** or by reloading the page. Only the optional theme
  preference is stored locally when permitted by the browser.
- **Credential guard**: JSON files containing credential or server configuration
  keys (such as `token`, `credentials`, `tls_key`, or `store_key_file`) are
  rejected immediately without displaying their values.
- **Offline mode only**: Live operator controls are not included in this
  portable archive and require running the local loopback operator process from
  an EMDA-DB source checkout.

## Legal notices

- `LICENSE`: EMDA-DB License 1.0 (`LicenseRef-EMDA-DB-1.0`), including Section 10.
- `NOTICE`: EMDA attribution and trademark notices.
- `assets/LICENSES.txt`: License texts and attribution notices for all bundled
  third-party frontend components and the embedded Geist font (SIL OFL 1.1).
"""
    return text.encode("utf-8")


def collect_package_files(root: Path) -> tuple[str, dict[str, bytes]]:
    version = read_cargo_version(root)
    files = {
        member: read_repo_file(root, source, source)
        for member, source in SOURCE_FILES.items()
    }
    validate_offline_assets(files)
    files[README_MEMBER] = render_offline_readme(version)
    files[CHECKSUMS] = checksum_lines(files)
    return version, files


def canonical_zip(files: dict[str, bytes], prefix: str) -> bytes:
    """Create a deterministic zip independent of filesystem times, modes, and order."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(
        buffer,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for name in sorted(files):
            member = zipfile.ZipInfo(f"{prefix}/{name}", date_time=FIXED_ZIP_DATE_TIME)
            member.compress_type = zipfile.ZIP_DEFLATED
            member.create_system = 3
            member.create_version = 20
            member.extract_version = 20
            member.flag_bits = 0
            member.internal_attr = 0
            member.external_attr = ZIP_REGULAR_FILE_ATTR
            member.extra = b""
            member.comment = b""
            archive.writestr(
                member,
                files[name],
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=9,
            )
    return buffer.getvalue()


def package_harbor_web(output_dir: Path, root: Path = ROOT) -> Path:
    version, files = collect_package_files(root)
    prefix = package_name(version)
    archive_name = archive_filename(version)
    zip_bytes = canonical_zip(files, prefix)
    outer_checksums = checksum_lines({archive_name: zip_bytes})

    if output_dir.exists():
        if not output_dir.is_dir():
            raise ValueError(f"output path is not a directory: {output_dir}")
        if any(output_dir.iterdir()):
            raise ValueError(f"output directory is not empty: {output_dir}")

    output_dir.mkdir(parents=True, exist_ok=True)
    archive_path = output_dir / archive_name
    archive_path.write_bytes(zip_bytes)
    (output_dir / CHECKSUMS).write_bytes(outer_checksums)
    return archive_path


def verify_harbor_web(output_dir: Path, root: Path = ROOT) -> Path:
    version, expected_files = collect_package_files(root)
    prefix = package_name(version)
    archive_name = archive_filename(version)

    if not output_dir.is_dir():
        raise ValueError(f"artifact directory is missing: {output_dir}")
    found = sorted(path.name for path in output_dir.iterdir())
    if found != sorted([archive_name, CHECKSUMS]):
        raise ValueError(
            f"artifact directory must contain exactly {archive_name} and {CHECKSUMS}, found {found}"
        )

    archive_path = output_dir / archive_name
    zip_bytes = read_regular_file(archive_path, "archive")
    if read_regular_file(output_dir / CHECKSUMS, CHECKSUMS) != checksum_lines({archive_name: zip_bytes}):
        raise ValueError("archive does not match SHA256SUMS")

    expected_members = sorted(f"{prefix}/{name}" for name in expected_files)
    extracted: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r") as archive:
        bad_member = archive.testzip()
        if bad_member is not None:
            raise ValueError(f"corrupt zip member: {bad_member}")
        infos = archive.infolist()
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            raise ValueError("archive contains duplicate members")
        if names != expected_members:
            raise ValueError("archive members or ordering do not match the expected layout")
        for info in infos:
            mode = (info.external_attr >> 16) & 0o170000
            if info.is_dir() or mode != stat.S_IFREG:
                raise ValueError(f"archive member is not a regular file: {info.filename}")
            if info.date_time != FIXED_ZIP_DATE_TIME:
                raise ValueError(f"archive member timestamp is not canonical: {info.filename}")
            rel_name = info.filename.removeprefix(f"{prefix}/")
            extracted[rel_name] = archive.read(info)

    if extracted[CHECKSUMS] != checksum_lines({k: v for k, v in extracted.items() if k != CHECKSUMS}):
        raise ValueError("archive contents do not match internal SHA256SUMS")

    for name, expected_data in expected_files.items():
        if extracted[name] != expected_data:
            raise ValueError(f"packaged {name} differs from expected source")

    if zip_bytes != canonical_zip(extracted, prefix):
        raise ValueError("archive metadata or compression is not canonical")

    return archive_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="directory for the packaged zip archive and SHA256SUMS",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="repository checkout root (defaults to this repository)",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="verify an existing archive and SHA256SUMS in --output-dir",
    )
    args = parser.parse_args(argv)
    try:
        path = (
            verify_harbor_web(args.output_dir, args.root)
            if args.verify
            else package_harbor_web(args.output_dir, args.root)
        )
    except (OSError, UnicodeDecodeError, ValueError, KeyError, zipfile.BadZipFile, tomllib.TOMLDecodeError) as error:
        print(f"harbor web packaging failed: {error}", file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
