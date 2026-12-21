#!/usr/bin/env python3
"""Package and verify a Linux or macOS server archive without publishing it.

``build`` takes an already built and tested emda-server binary. ``verify``
checks a downloaded artifact against the checked-out tag. Neither executes the
binary, and both work offline.
"""

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import struct
import sys
import tarfile
import tomllib

from release_notes import validate_tag

ROOT = Path(__file__).resolve().parent.parent
TARGET = "x86_64-unknown-linux-gnu"
ELF_TARGETS = {TARGET: 62, "aarch64-unknown-linux-gnu": 183}
MACH_TARGETS = {"x86_64-apple-darwin": 0x01000007, "aarch64-apple-darwin": 0x0100000C}
PACKAGE = "database-engine"
# Must match the cargo --features list in .github/workflows/release.yml.
FEATURES = ["packed-sql", "server"]
BINARY_MEMBER = "bin/emda-server"
REPOSITORY_FILES = {"LICENSE": "LICENSE", "NOTICE": "NOTICE", "README.md": "docs/LINUX_RELEASE.md"}
THIRD_PARTY_MEMBER = "THIRD_PARTY_LICENSES.txt"
CRATES_IO = "registry+https://github.com/rust-lang/crates.io-index"
NOTICE_SEPARATOR = b"\n" + b"=" * 72 + b"\n"
INFO_MEMBER = "BUILD-INFO.json"
CHECKSUMS = "SHA256SUMS"
LICENSE_NAME = re.compile(r"(?i)^(licen[sc]e|copying|copyright|notice|unlicense)")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_input(path: Path, label: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{label} is missing or is not a regular file: {path}")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"{label} is empty: {path}")
    return data


def require_binary(data: bytes, target: str) -> None:
    if target in MACH_TARGETS:
        # Only thin MH_EXECUTE images. Both ARM64 and Intel use 64-bit headers.
        if len(data) < 32 or data[:4] != bytes.fromhex("cffaedfe"):
            raise ValueError("expected a little-endian 64-bit Mach-O executable")
        cpu, _, kind, count, size = struct.unpack_from("<5I", data, 4)
        if cpu != MACH_TARGETS[target] or kind != 2:
            raise ValueError(f"wrong Mach-O architecture or file type for {target}")
        offset, end = 32, 32 + size
        if end > len(data) or count > size // 8:
            raise ValueError("truncated Mach-O load commands")
        macos = False
        for _ in range(count):
            if offset + 8 > end:
                raise ValueError("short Mach-O load command")
            cmd, length = struct.unpack_from("<II", data, offset)
            if length < 8 or length % 8 or offset + length > end:
                raise ValueError("invalid Mach-O load command size")
            if cmd == 0x32:  # LC_BUILD_VERSION, PLATFORM_MACOS
                if length < 24 or struct.unpack_from("<I", data, offset + 8)[0] != 1:
                    raise ValueError("expected macOS build platform")
                macos = True
            elif cmd == 0x24 and length == 16:  # LC_VERSION_MIN_MACOSX
                macos = True
            offset += length
        if offset != end or not macos:
            raise ValueError("missing or invalid macOS deployment target")
        return
    if target not in ELF_TARGETS:
        raise ValueError(f"unsupported target: {target}")
    # 64-bit little-endian ELF; type EXEC or DYN (PIE); machine EM_X86_64.
    if len(data) < 64 or data[:6] != b"\x7fELF\x02\x01":
        raise ValueError("binary is not a 64-bit little-endian ELF file")
    kind, machine = struct.unpack_from("<HH", data, 16)
    if kind not in (2, 3):
        raise ValueError("binary is not an ELF executable")
    if machine != ELF_TARGETS[target]:
        raise ValueError(f"binary targets ELF machine {machine}, not {target.split('-')[0]}")


def release_version(tag: str, root: Path) -> str:
    version = validate_tag(tag)
    with (root / "Cargo.toml").open("rb") as manifest:
        package_version = tomllib.load(manifest)["package"]["version"]
    if package_version != version:
        raise ValueError(f"tag version {version} does not match package version {package_version}")
    return version


def check_source(commit: str, epoch: int) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("commit must be a full lowercase 40-character SHA-1")
    if not 0 <= epoch < 8**11:
        raise ValueError("source date epoch is out of range")


def release_crates(metadata_path: Path, version: str) -> list[dict]:
    """Walk normal and build dependencies, excluding dev-only paths."""
    metadata = json.loads(read_input(metadata_path, "cargo metadata"))
    packages = {package["id"]: package for package in metadata["packages"]}
    nodes = {node["id"]: node for node in metadata["resolve"]["nodes"]}
    root = metadata["resolve"]["root"]
    if (packages[root]["name"], packages[root]["version"]) != (PACKAGE, version):
        raise ValueError(f"cargo metadata does not describe {PACKAGE} {version}")
    if not set(FEATURES).issubset(nodes[root]["features"]):
        raise ValueError("cargo metadata lacks release features")
    reached, pending = {root}, [root]
    while pending:
        for dependency in nodes[pending.pop()]["deps"]:
            included = any(kind["kind"] in (None, "build") for kind in dependency["dep_kinds"])
            if included and dependency["pkg"] not in reached:
                reached.add(dependency["pkg"])
                pending.append(dependency["pkg"])
    reached.remove(root)
    if not reached:
        raise ValueError("cargo metadata lists no dependencies")

    return sorted((packages[key] for key in reached), key=lambda p: (p["name"], p["version"]))


def notice_paths(directory: Path, declared: str | None) -> list[Path]:
    """Keep vendored terms with their crate, even when basenames repeat."""
    names = []
    pending = [directory]
    while pending:
        for path in pending.pop().iterdir():
            if path.is_symlink():
                raise ValueError(f"symlink in release dependency: {path}")
            if path.is_dir():
                pending.append(path)
                continue
            relative = path.relative_to(directory)
            if LICENSE_NAME.match(path.name) or (declared and relative == Path(declared)):
                if any(char in relative.as_posix() for char in "\r\n"):
                    raise ValueError("invalid crate notice path")
                names.append(relative)
    if declared and Path(declared) not in names:
        raise ValueError(f"missing or external declared license file: {declared}")
    return sorted(names, key=Path.as_posix)


def third_party_licenses(metadata_path: Path, version: str) -> bytes:
    output = [b"Normal and build dependencies from the emda-server Cargo metadata graph.\n"]
    crates = release_crates(metadata_path, version)
    for package in crates:
        if package.get("source") != CRATES_IO:
            raise ValueError("expected a crates.io release dependency")
        label = f"{package['name']} {package['version']}"
        directory = Path(package["manifest_path"]).parent
        files = notice_paths(directory, package.get("license_file"))
        # A vendored notice cannot substitute for the enclosing crate's terms.
        if not package.get("license_file") and not any(len(path.parts) == 1 for path in files):
            raise ValueError(f"no license file found for {label}")
        output.append(NOTICE_SEPARATOR)
        output.append(f"{label} ({package.get('license') or 'see license file'})\n".encode())
        for path in files:
            output.append(f"--- {path.as_posix()} ---\n".encode())
            output.append(read_input(directory / path, f"license file of {label}").rstrip(b"\n") + b"\n")
    notices = b"".join(output)
    if notices.count(NOTICE_SEPARATOR) != len(crates):
        raise ValueError("ambiguous crate notice separator")
    return notices


def cargo_inventory(root: Path, notices: bytes) -> dict:
    """Reconstruct the inventory offline from the checked-out lock and packaged notices."""
    lock = read_input(root / "Cargo.lock", "Cargo.lock")
    checksums = {}
    for package in tomllib.loads(lock.decode())["package"]:
        if package.get("source") != CRATES_IO:
            continue
        key = (package["name"], package["version"])
        checksum = package.get("checksum")
        if key in checksums or not isinstance(checksum, str) or not re.fullmatch("[a-f0-9]{64}", checksum):
            raise ValueError(f"duplicate crate or invalid checksum in Cargo.lock: {key}")
        checksums[key] = checksum

    crates = []
    previous = None
    for section in notices.split(NOTICE_SEPARATOR)[1:]:
        header, _, body = section.partition(b"\n")
        match = re.fullmatch(r"(\S+) (\S+) \((.+)\)", header.decode())
        if not match or not body.startswith(b"--- "):
            raise ValueError("invalid crate notice header")
        name, version, license_label = match.groups()
        key = (name, version)
        if key not in checksums or (previous is not None and previous >= key):
            raise ValueError(f"unexpected or unordered Cargo.lock dependency: {key}")
        previous = key
        crates.append(dict(name=name, version=version, license=license_label, checksum=checksums[key]))
    if not crates:
        raise ValueError("missing crate notices")
    return dict(cargo_lock_sha256=digest(lock), crates_io=crates)


def checksum_lines(files: dict[str, bytes]) -> bytes:
    return "".join(f"{digest(files[name])}  {name}\n" for name in sorted(files)).encode()


def build_info(version: str, commit: str, epoch: int, binary: bytes, inventory: dict,
               target: str = TARGET) -> bytes:
    info = {
        **inventory,
        "binary_sha256": digest(binary),
        "commit": commit,
        "features": FEATURES,
        "source_date_epoch": epoch,
        "target": target,
        "version": version,
    }
    return (json.dumps(info, indent=2, sort_keys=True) + "\n").encode()


def canonical_tar(files: dict[str, bytes], prefix: str, epoch: int) -> bytes:
    """Fixed order, ownership, modes and times, independent of the filesystem."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name in sorted(files):
            member = tarfile.TarInfo(f"{prefix}/{name}")
            member.size = len(files[name])
            member.mode = 0o755 if name == BINARY_MEMBER else 0o644
            member.mtime = epoch
            archive.addfile(member, io.BytesIO(files[name]))
    return buffer.getvalue()


def package_name(version: str, target: str = TARGET) -> str:
    return f"emda-db-{version}-{target}"


def package_sources(target: str) -> dict[str, str]:
    if target == TARGET:
        return REPOSITORY_FILES
    return {**REPOSITORY_FILES, "README.md": "docs/PLATFORM_BUILDS.md"}


def build(args: argparse.Namespace) -> Path:
    version = release_version(args.tag, args.root)
    check_source(args.commit, args.source_date_epoch)
    target = getattr(args, "target", TARGET)
    binary = read_input(args.binary, "binary")
    require_binary(binary, target)
    files = {name: read_input(args.root / source, source) for name, source in package_sources(target).items()}
    files[BINARY_MEMBER] = binary
    files[THIRD_PARTY_MEMBER] = third_party_licenses(args.cargo_metadata, version)
    inventory = cargo_inventory(args.root, files[THIRD_PARTY_MEMBER])
    files[INFO_MEMBER] = build_info(version, args.commit, args.source_date_epoch, binary, inventory, target)
    files[CHECKSUMS] = checksum_lines(files)

    prefix = package_name(version, target)
    compressed = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=compressed, mtime=0, compresslevel=9) as stream:
        stream.write(canonical_tar(files, prefix, args.source_date_epoch))

    if args.output.exists() and any(args.output.iterdir()):
        raise ValueError(f"output directory is not empty: {args.output}")
    args.output.mkdir(parents=True, exist_ok=True)
    name = f"{prefix}.tar.gz"
    (args.output / name).write_bytes(compressed.getvalue())
    (args.output / CHECKSUMS).write_bytes(checksum_lines({name: compressed.getvalue()}))
    return args.output / name


def verify(args: argparse.Namespace) -> Path:
    return verify_details(args)[0]


def verify_details(args: argparse.Namespace) -> tuple[Path, dict]:
    """Return provenance from the same bytes that passed all archive checks."""
    version = release_version(args.tag, args.root)
    check_source(args.commit, args.source_date_epoch)
    target = getattr(args, "target", TARGET)
    prefix = package_name(version, target)
    name = f"{prefix}.tar.gz"
    if not args.directory.is_dir():
        raise ValueError(f"artifact directory is missing: {args.directory}")
    found = sorted(path.name for path in args.directory.iterdir())
    if found != sorted([name, CHECKSUMS]):
        raise ValueError(f"artifact directory must contain exactly {name} and {CHECKSUMS}, found {found}")
    compressed = read_input(args.directory / name, "archive")
    if read_input(args.directory / CHECKSUMS, CHECKSUMS) != checksum_lines({name: compressed}):
        raise ValueError("archive does not match SHA256SUMS")

    tar_bytes = gzip.decompress(compressed)
    expected = {*REPOSITORY_FILES, BINARY_MEMBER, THIRD_PARTY_MEMBER, INFO_MEMBER, CHECKSUMS}
    files = {}
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as archive:
        members = archive.getmembers()
        if sorted(m.name for m in members) != sorted(f"{prefix}/{item}" for item in expected):
            raise ValueError("archive members do not match the release layout")
        for member in members:
            if not member.isreg():
                raise ValueError(f"archive member is not a regular file: {member.name}")
            files[member.name.removeprefix(f"{prefix}/")] = archive.extractfile(member).read()

    if files[CHECKSUMS] != checksum_lines({k: v for k, v in files.items() if k != CHECKSUMS}):
        raise ValueError("archive contents do not match the internal SHA256SUMS")
    require_binary(files[BINARY_MEMBER], target)
    inventory = cargo_inventory(args.root, files[THIRD_PARTY_MEMBER])
    if files[INFO_MEMBER] != build_info(version, args.commit, args.source_date_epoch, files[BINARY_MEMBER], inventory, target):
        raise ValueError("BUILD-INFO.json does not match this tag, commit and binary")
    for member, source in package_sources(target).items():
        if files[member] != read_input(args.root / source, source):
            raise ValueError(f"packaged {member} differs from {source}")
    if args.cargo_metadata is not None:
        expected_text = third_party_licenses(args.cargo_metadata, version)
        if files[THIRD_PARTY_MEMBER] != expected_text:
            raise ValueError("third-party license text differs from the Cargo dependency graph")
    if tar_bytes != canonical_tar(files, prefix, args.source_date_epoch):
        raise ValueError("archive metadata or layout is not canonical")
    return args.directory / name, dict(
        archive_sha256=digest(compressed),
        build_info_sha256=digest(files[INFO_MEMBER]),
        **json.loads(files[INFO_MEMBER]),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command, handler in (("build", build), ("verify", verify)):
        sub = commands.add_parser(command)
        sub.set_defaults(handler=handler)
        sub.add_argument("--target", choices=[*ELF_TARGETS, *MACH_TARGETS], default=TARGET)
        sub.add_argument("--tag", required=True)
        sub.add_argument("--commit", required=True)
        sub.add_argument("--source-date-epoch", type=int, required=True)
        sub.add_argument("--root", type=Path, default=ROOT, help="repository checkout")
        if command == "build":
            sub.add_argument("--binary", type=Path, required=True)
            sub.add_argument("--cargo-metadata", type=Path, required=True)
            sub.add_argument("--output", type=Path, required=True)
        else:
            sub.add_argument("--directory", type=Path, required=True)
            sub.add_argument("--cargo-metadata", type=Path,
                             help="compare notices with the resolved crates and local license files")
    args = parser.parse_args()
    try:
        path = args.handler(args)
    except (OSError, ValueError, KeyError, EOFError, tarfile.TarError, tomllib.TOMLDecodeError) as error:
        print(f"server packaging failed: {error}", file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
