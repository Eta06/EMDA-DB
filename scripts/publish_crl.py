#!/usr/bin/env python3.15
"""Verify and atomically replace an explicitly configured local CRL file.

Validates a staged full X.509 CRL against its configured CA/issuer certificate,
enforces freshness and strict monotonic CRL number progression against the
current target file, runs optional leaf and listener TLS preflight checks, and
replaces the destination atomically via fsynced temp file + rename.
"""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Matches emda-server's MAX_CONFIG_BYTES (1 MiB) for DER CRLs.
MAX_DER_CRL_BYTES = 1024 * 1024
MAX_PEM_INPUT_BYTES = 2 * 1024 * 1024
DEFAULT_MODE = 0o600
OPENSSL_TIMEOUT_SECONDS = 15
FORMATS = ("der", "pem", "pem-bundle")
PURPOSES = ("sslserver", "sslclient")
_FORBIDDEN_IDP_MARKERS = (
    "indirect crl",
    "only user certificates",
    "only ca certificates",
    "only attribute certificates",
    "only contains user certs",
    "only contains ca certs",
    "only contains attribute certs",
    "only some reasons",
)


class PublishError(RuntimeError):
    """Raised when CRL validation, anti-rollback, preflight, or publication fails."""


@dataclass(frozen=True)
class CertInfo:
    pem: bytes
    der: bytes
    sha256: str
    subject: str
    not_before: datetime
    not_after: datetime
    is_ca: bool
    allows_crl_sign: bool
    subject_key_id: str | None


@dataclass(frozen=True)
class CrlInfo:
    der: bytes
    pem: bytes
    sha256: str
    issuer: str
    last_update: datetime
    next_update: datetime
    crl_number: int
    authority_key_id: str | None
    revoked_count: int


def default_openssl() -> str:
    env = os.environ.get("OPENSSL")
    if env:
        return env
    homebrew = Path("/opt/homebrew/bin/openssl")
    if homebrew.is_file():
        return str(homebrew)
    found = shutil.which("openssl")
    if not found:
        raise PublishError("OpenSSL executable not found; pass --openssl")
    return found


def run_openssl(
    openssl: str,
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    try:
        result = subprocess.run(
            [openssl, *args],
            input=input_bytes,
            capture_output=True,
            timeout=OPENSSL_TIMEOUT_SECONDS,
            check=False,
        )
    except OSError as error:
        raise PublishError(f"failed to execute OpenSSL ({openssl}): {error}") from error
    except subprocess.TimeoutExpired as error:
        raise PublishError(f"OpenSSL timed out running {args[0]}") from error
    if check and result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise PublishError(f"OpenSSL {args[0]} failed: {detail or f'exit {result.returncode}'}")
    return result


def read_regular_file(path: Path, max_bytes: int, *, forbid_symlink: bool = False) -> bytes:
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    if forbid_symlink:
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError as error:
        if forbid_symlink and error.errno == getattr(os, "ELOOP", 40):
            raise PublishError(f"refusing symlink: {path}") from error
        raise PublishError(f"cannot open {path}: {error}") from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PublishError(f"expected a regular file: {path}")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes - total + 1))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise PublishError(f"file exceeds {max_bytes} byte limit: {path}")
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if not data:
        raise PublishError(f"file is empty: {path}")
    return data


def split_pem_blocks(raw: bytes, label: str) -> list[tuple[str, bytes]]:
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as error:
        raise PublishError(f"{label} is not valid ASCII PEM") from error
    blocks: list[tuple[str, bytes]] = []
    current_type: str | None = None
    current_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if current_type is None:
            if not stripped:
                continue
            match = re.fullmatch(r"-----BEGIN ([A-Z0-9 ]+)-----", stripped)
            if not match:
                raise PublishError(f"{label} contains unexpected data outside PEM blocks")
            current_type = match.group(1)
            current_lines = [stripped]
        else:
            if stripped.startswith("-----BEGIN "):
                raise PublishError(f"{label} contains nested PEM BEGIN marker")
            current_lines.append(stripped)
            if stripped == f"-----END {current_type}-----":
                pem = ("\n".join(current_lines) + "\n").encode("ascii")
                blocks.append((current_type, pem))
                current_type = None
                current_lines = []
            elif stripped.startswith("-----END "):
                raise PublishError(f"{label} contains mismatched PEM END marker")
    if current_type is not None:
        raise PublishError(f"{label} contains an unclosed PEM block ({current_type})")
    if not blocks:
        raise PublishError(f"{label} contains no PEM blocks")
    return blocks


def parse_asn1_time(value: str, label: str) -> datetime:
    cleaned = " ".join(value.strip().split())
    if not cleaned or cleaned.upper() in {"NONE", "<NONE>"}:
        raise PublishError(f"missing {label}")
    for fmt in ("%b %d %H:%M:%S %Y GMT", "%Y-%m-%d %H:%M:%SZ"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise PublishError(f"unparseable {label}: {value!r}")


def parse_now(value: str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    stripped = value.strip()
    if re.fullmatch(r"[0-9]+", stripped):
        return datetime.fromtimestamp(int(stripped), tz=timezone.utc)
    iso = stripped[:-1] + "+00:00" if stripped.endswith("Z") else stripped
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError as error:
        raise PublishError(f"invalid --now timestamp: {value!r}") from error
    if parsed.tzinfo is None:
        raise PublishError("--now ISO-8601 timestamp must include timezone (e.g. Z)")
    return parsed.astimezone(timezone.utc)


def parse_mode(value: str) -> int:
    try:
        mode = int(value, 8)
    except ValueError as error:
        raise PublishError(f"invalid octal --mode: {value!r}") from error
    if not 0 <= mode <= 0o777:
        raise PublishError(f"--mode out of range: {value!r}")
    if mode & 0o002:
        raise PublishError(f"refusing world-writable mode 0{mode:03o}")
    if not (mode & 0o400):
        raise PublishError(f"mode 0{mode:03o} must allow owner read")
    return mode


def normalize_key_id(raw: str) -> str | None:
    cleaned = raw.strip()
    if cleaned.lower().startswith("keyid:"):
        cleaned = cleaned[6:].strip()
    if re.fullmatch(r"[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2})*", cleaned):
        return cleaned.replace(":", "").lower()
    return None


def parse_extensions_section(text: str, section_header: str) -> dict[str, list[str]]:
    lines = text.splitlines()
    extensions: dict[str, list[str]] = {}
    in_section = False
    section_indent = 0
    current_name: str | None = None
    header_indent = 0
    for line in lines:
        if not in_section:
            if line.strip() == section_header:
                in_section = True
                section_indent = len(line) - len(line.lstrip(" "))
            continue
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= section_indent:
            break
        if current_name is None or indent <= header_indent:
            header_indent = indent
            name = line.strip().split(":", 1)[0].strip()
            current_name = name
            extensions.setdefault(name, [])
        else:
            extensions[current_name].append(line.strip())
    return extensions


def parse_cert(openssl: str, pem: bytes) -> CertInfo:
    der = run_openssl(openssl, ["x509", "-inform", "PEM", "-outform", "DER"], input_bytes=pem).stdout
    canonical_pem = run_openssl(
        openssl, ["x509", "-inform", "DER", "-outform", "PEM"], input_bytes=der
    ).stdout
    meta = run_openssl(
        openssl,
        [
            "x509",
            "-inform",
            "DER",
            "-noout",
            "-nameopt",
            "RFC2253",
            "-subject",
            "-startdate",
            "-enddate",
            "-text",
        ],
        input_bytes=der,
    ).stdout.decode("utf-8", errors="replace")
    subject = not_before = not_after = None
    for line in meta.splitlines():
        if subject is None and line.startswith("subject="):
            subject = line.split("=", 1)[1].strip()
        elif not_before is None and line.startswith("notBefore="):
            not_before = parse_asn1_time(line.split("=", 1)[1], "certificate notBefore")
        elif not_after is None and line.startswith("notAfter="):
            not_after = parse_asn1_time(line.split("=", 1)[1], "certificate notAfter")
        if subject is not None and not_before is not None and not_after is not None:
            break
    if not subject or not_before is None or not_after is None:
        raise PublishError("failed to parse CA certificate metadata")
    extensions = parse_extensions_section(meta, "X509v3 extensions:")
    bc_lines = extensions.get("X509v3 Basic Constraints", [])
    ku_lines = extensions.get("X509v3 Key Usage", [])
    ski_lines = extensions.get("X509v3 Subject Key Identifier", [])
    is_ca = any("CA:TRUE" in entry for entry in bc_lines)
    ku_tokens = {token.strip() for entry in ku_lines for token in entry.split(",")}
    allows_crl_sign = "CRL Sign" in ku_tokens
    ski = next((kid for entry in ski_lines if (kid := normalize_key_id(entry))), None)
    return CertInfo(
        pem=canonical_pem,
        der=der,
        sha256=hashlib.sha256(der).hexdigest(),
        subject=subject,
        not_before=not_before,
        not_after=not_after,
        is_ca=is_ca,
        allows_crl_sign=allows_crl_sign,
        subject_key_id=ski,
    )


def load_ca_certs(openssl: str, path: Path) -> list[CertInfo]:
    raw = read_regular_file(path, MAX_PEM_INPUT_BYTES)
    blocks = split_pem_blocks(raw, f"CA bundle {path}")
    certs: list[CertInfo] = []
    for block_type, pem in blocks:
        if block_type != "CERTIFICATE":
            raise PublishError(
                f"CA bundle {path} must contain only CERTIFICATE blocks, found {block_type}"
            )
        certs.append(parse_cert(openssl, pem))
    return certs


def load_single_cert(openssl: str, path: Path, label: str) -> CertInfo:
    raw = read_regular_file(path, MAX_PEM_INPUT_BYTES)
    blocks = split_pem_blocks(raw, f"{label} {path}")
    if len(blocks) != 1 or blocks[0][0] != "CERTIFICATE":
        raise PublishError(f"{label} {path} must contain exactly one CERTIFICATE block")
    return parse_cert(openssl, blocks[0][1])


def parse_crl_bytes(openssl: str, raw: bytes, *, expected_encoding: str | None, label: str) -> CrlInfo:
    is_pem = raw.lstrip().startswith(b"-----BEGIN ")
    if expected_encoding == "pem" and not is_pem:
        raise PublishError(f"{label} is not PEM-encoded")
    if expected_encoding == "der" and is_pem:
        raise PublishError(f"{label} must be DER-encoded, not PEM")

    if is_pem:
        blocks = split_pem_blocks(raw, label)
        if len(blocks) != 1 or blocks[0][0] != "X509 CRL":
            raise PublishError(f"{label} must contain exactly one X509 CRL PEM block")
        der = run_openssl(
            openssl, ["crl", "-inform", "PEM", "-outform", "DER"], input_bytes=blocks[0][1]
        ).stdout
    else:
        if len(raw) > MAX_DER_CRL_BYTES:
            raise PublishError(f"{label} exceeds {MAX_DER_CRL_BYTES} byte DER limit")
        der = run_openssl(
            openssl, ["crl", "-inform", "DER", "-outform", "DER"], input_bytes=raw
        ).stdout
        if der != raw:
            raise PublishError(f"{label} contains trailing or non-canonical DER bytes")

    if not der or len(der) > MAX_DER_CRL_BYTES:
        raise PublishError(f"{label} DER size ({len(der)} bytes) exceeds {MAX_DER_CRL_BYTES} byte limit")
    pem = run_openssl(openssl, ["crl", "-inform", "DER", "-outform", "PEM"], input_bytes=der).stdout
    meta = run_openssl(
        openssl,
        [
            "crl",
            "-inform",
            "DER",
            "-noout",
            "-nameopt",
            "RFC2253",
            "-issuer",
            "-lastupdate",
            "-nextupdate",
            "-crlnumber",
            "-text",
        ],
        input_bytes=der,
    ).stdout.decode("utf-8", errors="replace")

    issuer = last_update = next_update = raw_number = None
    for line in meta.splitlines():
        if issuer is None and line.startswith("issuer="):
            issuer = line.split("=", 1)[1].strip()
        elif last_update is None and line.startswith("lastUpdate="):
            last_update = parse_asn1_time(line.split("=", 1)[1], f"{label} lastUpdate")
        elif next_update is None and line.startswith("nextUpdate="):
            next_update = parse_asn1_time(line.split("=", 1)[1], f"{label} nextUpdate")
        elif raw_number is None and line.startswith("crlNumber="):
            raw_number = line.split("=", 1)[1].strip()
        if all(item is not None for item in (issuer, last_update, next_update, raw_number)):
            break

    if not issuer or last_update is None or next_update is None:
        raise PublishError(f"{label} is missing required CRL header fields")
    if not raw_number or raw_number.upper() in {"NONE", "<NONE>"}:
        raise PublishError(f"{label} is missing required X509v3 CRL Number extension")
    if not re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]+", raw_number):
        raise PublishError(f"{label} has invalid CRL number: {raw_number!r}")
    crl_number = int(raw_number, 16)

    extensions = parse_extensions_section(meta, "CRL extensions:")
    if "X509v3 Delta CRL Indicator" in extensions:
        raise PublishError(f"{label} is a delta CRL; a full CRL is required")
    for line in extensions.get("X509v3 Issuing Distribution Point", []):
        lowered = line.lower()
        if any(marker in lowered for marker in _FORBIDDEN_IDP_MARKERS):
            raise PublishError(
                f"{label} has unsupported Issuing Distribution Point scope ({line}); full CRL required"
            )
    aki_lines = extensions.get("X509v3 Authority Key Identifier", [])
    authority_key_id = next((kid for entry in aki_lines if (kid := normalize_key_id(entry))), None)

    revoked_count = 0
    in_revoked = False
    for line in meta.splitlines():
        stripped = line.strip()
        if not in_revoked:
            if stripped == "Revoked Certificates:":
                in_revoked = True
            continue
        if line.startswith("    Signature Algorithm:"):
            break
        if stripped.startswith("Serial Number:"):
            revoked_count += 1
    return CrlInfo(
        der=der,
        pem=pem,
        sha256=hashlib.sha256(der).hexdigest(),
        issuer=issuer,
        last_update=last_update,
        next_update=next_update,
        crl_number=crl_number,
        authority_key_id=authority_key_id,
        revoked_count=revoked_count,
    )


def verify_crl_signature_against_cert(openssl: str, crl: CrlInfo, cert: CertInfo, scratch: Path) -> bool:
    cert_path = scratch / f"ca-{cert.sha256[:16]}.pem"
    if not cert_path.exists():
        cert_path.write_bytes(cert.pem)
    result = run_openssl(
        openssl,
        [
            "crl",
            "-inform",
            "DER",
            "-noout",
            "-verify",
            "-no-CAfile",
            "-no-CApath",
            "-no-CAstore",
            "-CAfile",
            str(cert_path),
        ],
        input_bytes=crl.der,
        check=False,
    )
    output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    return result.returncode == 0 and "verify OK" in output


def verify_issuer_chain(
    openssl: str, ca_pem_path: Path, issuer: CertInfo, now: datetime, scratch: Path
) -> None:
    issuer_path = scratch / "explicit-issuer.pem"
    issuer_path.write_bytes(issuer.pem)
    result = run_openssl(
        openssl,
        [
            "verify",
            "-x509_strict",
            "-check_ss_sig",
            "-no-CApath",
            "-no-CAstore",
            "-attime",
            str(int(now.timestamp())),
            "-CAfile",
            str(ca_pem_path),
            str(issuer_path),
        ],
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
        raise PublishError(f"explicit --issuer certificate does not chain to --ca: {detail}")


def select_signing_issuer(
    openssl: str,
    crl: CrlInfo,
    candidates: list[CertInfo],
    now: datetime,
    scratch: Path,
) -> CertInfo:
    verified: list[CertInfo] = []
    for cert in candidates:
        if cert.subject != crl.issuer:
            continue
        if verify_crl_signature_against_cert(openssl, crl, cert, scratch):
            verified.append(cert)
    if not verified:
        raise PublishError(
            f"CRL signature verification failed against configured CA/issuer (CRL issuer: {crl.issuer})"
        )
    reasons: list[str] = []
    for cert in verified:
        if not cert.is_ca:
            reasons.append(f"signer {cert.sha256[:12]} lacks Basic Constraints CA:TRUE")
            continue
        if not cert.allows_crl_sign:
            reasons.append(f"signer {cert.sha256[:12]} lacks Key Usage CRL Sign")
            continue
        if not (cert.not_before <= now < cert.not_after):
            reasons.append(
                f"signer {cert.sha256[:12]} is not valid at {now.isoformat()} "
                f"({cert.not_before.isoformat()} .. {cert.not_after.isoformat()})"
            )
            continue
        if crl.authority_key_id and cert.subject_key_id and crl.authority_key_id != cert.subject_key_id:
            reasons.append(
                f"CRL authorityKeyIdentifier ({crl.authority_key_id}) does not match "
                f"signer subjectKeyIdentifier ({cert.subject_key_id})"
            )
            continue
        return cert
    raise PublishError("; ".join(reasons))


def verify_freshness(
    crl: CrlInfo,
    now: datetime,
    *,
    min_validity_seconds: int,
    max_clock_skew_seconds: int,
    min_crl_number: int | None,
) -> None:
    if min_validity_seconds < 0:
        raise PublishError("--min-validity-seconds must be >= 0")
    if max_clock_skew_seconds < 0:
        raise PublishError("--max-clock-skew-seconds must be >= 0")
    if min_crl_number is not None and min_crl_number < 0:
        raise PublishError("--min-crl-number must be >= 0")
    if crl.next_update <= crl.last_update:
        raise PublishError(
            f"candidate CRL nextUpdate ({crl.next_update.isoformat()}) must be after "
            f"lastUpdate ({crl.last_update.isoformat()})"
        )
    if crl.last_update > now + timedelta(seconds=max_clock_skew_seconds):
        raise PublishError(
            f"candidate CRL lastUpdate ({crl.last_update.isoformat()}) is in the future "
            f"relative to {now.isoformat()}"
        )
    deadline = now + timedelta(seconds=min_validity_seconds)
    if crl.next_update <= deadline:
        raise PublishError(
            f"candidate CRL is stale or expires too soon: nextUpdate={crl.next_update.isoformat()}, "
            f"required > {deadline.isoformat()}"
        )
    if min_crl_number is not None and crl.crl_number < min_crl_number:
        raise PublishError(
            f"candidate CRL number {crl.crl_number} is below --min-crl-number {min_crl_number}"
        )


def parse_existing_target(openssl: str, target: Path, fmt: str) -> CrlInfo:
    max_bytes = MAX_DER_CRL_BYTES if fmt == "der" else MAX_PEM_INPUT_BYTES
    raw = read_regular_file(target, max_bytes, forbid_symlink=True)
    if fmt == "der":
        return parse_crl_bytes(openssl, raw, expected_encoding="der", label=f"current target {target}")
    if fmt == "pem":
        return parse_crl_bytes(openssl, raw, expected_encoding="pem", label=f"current target {target}")
    blocks = split_pem_blocks(raw, f"current target {target}")
    cert_blocks = [pem for kind, pem in blocks if kind == "CERTIFICATE"]
    crl_blocks = [pem for kind, pem in blocks if kind == "X509 CRL"]
    other = [kind for kind, _ in blocks if kind not in {"CERTIFICATE", "X509 CRL"}]
    if other or not cert_blocks or len(crl_blocks) != 1:
        raise PublishError(
            f"current pem-bundle target {target} must contain >=1 CERTIFICATE and exactly 1 X509 CRL block"
        )
    return parse_crl_bytes(openssl, crl_blocks[0], expected_encoding="pem", label=f"current target {target}")


def verify_monotonic_against_current(
    openssl: str,
    candidate: CrlInfo,
    current: CrlInfo,
    signer: CertInfo,
    scratch: Path,
) -> None:
    if current.issuer != candidate.issuer:
        raise PublishError(
            f"issuer mismatch against current target: current={current.issuer!r}, "
            f"candidate={candidate.issuer!r}"
        )
    if not verify_crl_signature_against_cert(openssl, current, signer, scratch):
        raise PublishError(
            "current target CRL does not verify against the same signing issuer certificate; "
            "refusing to bypass monotonicity across an issuer key change or corrupted target"
        )
    if current.authority_key_id and candidate.authority_key_id:
        if current.authority_key_id != candidate.authority_key_id:
            raise PublishError(
                f"authorityKeyIdentifier mismatch against current target: "
                f"current={current.authority_key_id}, candidate={candidate.authority_key_id}"
            )
    if candidate.crl_number <= current.crl_number:
        raise PublishError(
            f"stale rollback rejected: candidate CRL number {candidate.crl_number} "
            f"is not strictly greater than current CRL number {current.crl_number}"
        )
    if candidate.last_update < current.last_update:
        raise PublishError(
            f"stale rollback rejected: candidate lastUpdate ({candidate.last_update.isoformat()}) "
            f"precedes current lastUpdate ({current.last_update.isoformat()})"
        )


def verify_leaf_expectations(
    openssl: str,
    ca_pem_path: Path,
    issuer_pem_path: Path | None,
    crl_pem_path: Path,
    now: datetime,
    *,
    expect_valid: list[Path],
    expect_revoked: list[Path],
    purpose: str | None,
    hostname: str | None,
) -> None:
    base = [
        "verify",
        "-x509_strict",
        "-check_ss_sig",
        "-no-CApath",
        "-no-CAstore",
        "-attime",
        str(int(now.timestamp())),
        "-CAfile",
        str(ca_pem_path),
    ]
    if issuer_pem_path is not None:
        base.extend(["-untrusted", str(issuer_pem_path)])
    if purpose:
        base.extend(["-purpose", purpose])
    if hostname and purpose != "sslclient":
        base.extend(["-verify_hostname", hostname])

    for cert_path in expect_valid:
        read_regular_file(cert_path, MAX_PEM_INPUT_BYTES)
        result = run_openssl(
            openssl, [*base, "-CRLfile", str(crl_pem_path), "-crl_check", str(cert_path)], check=False
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
            raise PublishError(f"expected-valid certificate failed CRL preflight ({cert_path}): {detail}")

    for cert_path in expect_revoked:
        read_regular_file(cert_path, MAX_PEM_INPUT_BYTES)
        baseline = run_openssl(openssl, [*base, str(cert_path)], check=False)
        if baseline.returncode != 0:
            detail = (baseline.stderr or baseline.stdout).decode("utf-8", errors="replace").strip()
            raise PublishError(
                f"expected-revoked certificate is not valid even without CRL ({cert_path}): {detail}"
            )
        checked = run_openssl(
            openssl, [*base, "-CRLfile", str(crl_pem_path), "-crl_check", str(cert_path)], check=False
        )
        detail = (checked.stderr + checked.stdout).decode("utf-8", errors="replace").strip()
        if checked.returncode == 0:
            raise PublishError(
                f"expected-revoked certificate was still accepted by candidate CRL ({cert_path})"
            )
        if not re.search(r"^error 23 at 0 depth lookup: certificate revoked[ \t]*$", detail, re.I | re.M):
            raise PublishError(
                f"expected-revoked certificate failed for a reason other than revocation "
                f"({cert_path}): {detail}"
            )


def run_listener_tls_preflight(
    chain: Path,
    key: Path,
    hostname: str,
    ca_pem_path: Path,
    bundle_pem_path: Path,
    *,
    quiet: bool,
) -> None:
    from scripts import check_listener_tls

    pilot = check_listener_tls.pilot
    supported, reason = pilot.drill.check_hybrid_tls_support()
    if not supported:
        raise PublishError(f"listener TLS preflight unavailable: {reason}")
    try:
        server, verified = check_listener_tls.verify_listener(chain, key, hostname, [ca_pem_path])
    except (OSError, ValueError, RuntimeError, AttributeError) as error:
        raise PublishError(f"listener TLS preflight failed: {error}") from error

    # Use the exact same server identity with a fresh client enforcing
    # the candidate leaf CRL. Report success only after both handshakes.
    try:
        client = pilot.tls_context(ssl.PROTOCOL_TLS_CLIENT)
        client.hostname_checks_common_name = False
        client.verify_flags |= ssl.VERIFY_CRL_CHECK_LEAF
        client.load_verify_locations(cafile=bundle_pem_path)
        pilot.handshake_contexts(server, client, hostname)
    except (OSError, ValueError, RuntimeError, AttributeError) as error:
        raise PublishError(f"listener hybrid TLS CRL preflight failed: {error}") from error
    if not quiet:
        check_listener_tls.print_verified(hostname, verified)


def atomic_write_target(target: Path, payload: bytes, mode: int, dir_fd: int) -> None:
    tmp_fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    tmp_path = Path(tmp_name)
    replaced = False
    try:
        with os.fdopen(tmp_fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        replaced = True
        try:
            os.fsync(dir_fd)
        except OSError as error:
            raise PublishError(
                f"{target} replaced but directory sync failed, durability unknown. "
                "Inspect the installed list before retrying."
            ) from error
    finally:
        if not replaced:
            with contextlib.suppress(OSError):
                tmp_path.unlink()


def publish_crl(
    *,
    crl_path: Path,
    ca_path: Path,
    target_path: Path,
    fmt: str,
    issuer_path: Path | None = None,
    management_issuer_crl: Path | None = None,
    initial: bool = False,
    min_crl_number: int | None = None,
    min_validity_seconds: int = 0,
    max_clock_skew_seconds: int = 0,
    now: datetime | None = None,
    mode: int | None = None,
    check_only: bool = False,
    expect_valid: list[Path] | None = None,
    expect_revoked: list[Path] | None = None,
    purpose: str | None = None,
    hostname: str | None = None,
    chain_path: Path | None = None,
    key_path: Path | None = None,
    openssl: str | None = None,
    quiet: bool = False,
) -> dict[str, object]:
    if fmt not in FORMATS:
        raise PublishError(f"unsupported --format {fmt!r}; expected one of {', '.join(FORMATS)}")
    if (chain_path is None) != (key_path is None):
        raise PublishError("--chain and --key must be provided together")
    if chain_path is not None and not hostname:
        raise PublishError("--chain and --key require --hostname")
    if not target_path.parent.is_dir():
        raise PublishError(f"target parent directory does not exist: {target_path.parent}")

    openssl_bin = openssl or default_openssl()
    check_time = now if now is not None else datetime.now(timezone.utc)
    if check_time.tzinfo is None:
        raise PublishError("now timestamp must be timezone-aware UTC")

    ca_certs = load_ca_certs(openssl_bin, ca_path)
    ca_pem_bytes = b"".join(cert.pem for cert in ca_certs)
    explicit_issuer = load_single_cert(openssl_bin, issuer_path, "issuer") if issuer_path else None

    # The intermediate must itself have a current, trusted revocation status.
    intermediate = (fmt == "der" and purpose == "sslclient" and explicit_issuer is not None
                    and explicit_issuer.pem not in {cert.pem for cert in ca_certs})
    if intermediate and management_issuer_crl is None:
        raise PublishError("management client CRLs require a direct issuer in --ca or --management-issuer-crl")
    if management_issuer_crl is not None:
        if not intermediate:
            raise PublishError("--management-issuer-crl requires DER, sslclient and an intermediate --issuer")
        if management_issuer_crl.resolve() == target_path.resolve():
            raise PublishError("management CRLs require separate targets")

    candidate_raw = read_regular_file(crl_path, MAX_PEM_INPUT_BYTES)
    candidate = parse_crl_bytes(openssl_bin, candidate_raw, expected_encoding=None, label=f"candidate CRL {crl_path}")

    with tempfile.TemporaryDirectory(prefix="emda-crl-preflight-") as scratch_name:
        scratch = Path(scratch_name)
        ca_tmp = scratch / "ca.pem"
        ca_tmp.write_bytes(ca_pem_bytes)
        issuer_tmp: Path | None = None
        if explicit_issuer is not None:
            verify_issuer_chain(openssl_bin, ca_tmp, explicit_issuer, check_time, scratch)
            issuer_tmp = scratch / "issuer.pem"
            issuer_tmp.write_bytes(explicit_issuer.pem)
            signing_candidates = [explicit_issuer]
        else:
            signing_candidates = ca_certs

        if management_issuer_crl is not None:
            parent = parse_crl_bytes(
                openssl_bin, read_regular_file(management_issuer_crl, MAX_DER_CRL_BYTES, forbid_symlink=True),
                expected_encoding="der", label="management issuer CRL",
            )
            if parent.issuer == candidate.issuer:
                raise PublishError("management CRLs require distinct issuers")
            select_signing_issuer(openssl_bin, parent, ca_certs, check_time, scratch)
            verify_freshness(parent, check_time, min_validity_seconds=min_validity_seconds,
                             max_clock_skew_seconds=max_clock_skew_seconds, min_crl_number=None)
            parent_tmp = scratch / "management-issuer.crl"
            parent_tmp.write_bytes(parent.pem)
            verify_leaf_expectations(openssl_bin, ca_tmp, None, parent_tmp, check_time,
                                     expect_valid=[issuer_tmp], expect_revoked=[], purpose=None, hostname=None)

        signer = select_signing_issuer(openssl_bin, candidate, signing_candidates, check_time, scratch)
        verify_freshness(
            candidate,
            check_time,
            min_validity_seconds=min_validity_seconds,
            max_clock_skew_seconds=max_clock_skew_seconds,
            min_crl_number=min_crl_number,
        )

        crl_tmp = scratch / "candidate.crl"
        crl_tmp.write_bytes(candidate.pem)
        bundle_bytes = ca_pem_bytes + candidate.pem
        bundle_tmp = scratch / "bundle.pem"
        bundle_tmp.write_bytes(bundle_bytes)

        verify_leaf_expectations(
            openssl_bin,
            ca_tmp,
            issuer_tmp,
            crl_tmp,
            check_time,
            expect_valid=expect_valid or [],
            expect_revoked=expect_revoked or [],
            purpose=purpose,
            hostname=hostname,
        )
        if chain_path is not None and key_path is not None and hostname is not None:
            run_listener_tls_preflight(
                chain_path, key_path, hostname, ca_tmp, bundle_tmp, quiet=quiet
            )

        if fmt == "der":
            payload = candidate.der
        elif fmt == "pem":
            payload = candidate.pem
        else:
            payload = bundle_bytes

        # Serialize concurrent local publishers against target.parent so current-file
        # anti-rollback checks and atomic replacement execute under one lock.
        dir_fd = os.open(target_path.parent, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        try:
            fcntl.flock(dir_fd, fcntl.LOCK_EX)
            try:
                existing_stat = os.lstat(target_path)
            except FileNotFoundError:
                existing_stat = None

            previous_crl_number: int | None = None
            if existing_stat is None:
                if not initial:
                    raise PublishError(
                        f"target CRL does not exist ({target_path}); pass --initial for first-time provisioning"
                    )
                target_mode = mode if mode is not None else DEFAULT_MODE
            else:
                if stat.S_ISLNK(existing_stat.st_mode):
                    raise PublishError(f"target must not be a symlink: {target_path}")
                if not stat.S_ISREG(existing_stat.st_mode):
                    raise PublishError(f"target must be a regular file: {target_path}")
                if initial:
                    raise PublishError(
                        f"target CRL already exists ({target_path}); omit --initial to enforce monotonic update"
                    )
                existing_mode = stat.S_IMODE(existing_stat.st_mode)
                if mode is None and (existing_mode & 0o002):
                    raise PublishError(
                        f"existing target {target_path} is world-writable (0{existing_mode:03o}); fix permissions first"
                    )
                target_mode = mode if mode is not None else existing_mode
                current = parse_existing_target(openssl_bin, target_path, fmt)
                verify_monotonic_against_current(openssl_bin, candidate, current, signer, scratch)
                previous_crl_number = current.crl_number

            # Apply CLI permission rules to API calls and inherited modes too.
            parse_mode(format(target_mode, "o"))
            # Signature checks and the publisher lock may take us past nextUpdate.
            if now is None:
                publication_time = datetime.now(timezone.utc)
                verify_freshness(
                    candidate, publication_time, min_validity_seconds=min_validity_seconds,
                    max_clock_skew_seconds=max_clock_skew_seconds, min_crl_number=min_crl_number,
                )
                if not signer.not_before <= publication_time < signer.not_after:
                    raise PublishError("CRL signer is no longer valid at publication")
            if not check_only:
                atomic_write_target(target_path, payload, target_mode, dir_fd)
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(dir_fd, fcntl.LOCK_UN)
            os.close(dir_fd)

    return {
        "action": "check_only" if check_only else "published",
        "format": fmt,
        "target": str(target_path),
        "issuer": candidate.issuer,
        "signer_sha256": signer.sha256,
        "crl_number": candidate.crl_number,
        "previous_crl_number": previous_crl_number,
        "revoked_count": candidate.revoked_count,
        "last_update": candidate.last_update.isoformat().replace("+00:00", "Z"),
        "next_update": candidate.next_update.isoformat().replace("+00:00", "Z"),
        "crl_der_sha256": candidate.sha256,
        "output_sha256": hashlib.sha256(payload).hexdigest(),
        "output_bytes": len(payload),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crl", required=True, type=Path, help="staged candidate CRL (PEM or DER)")
    parser.add_argument("--ca", required=True, type=Path, help="trusted CA certificate PEM bundle (certs only)")
    parser.add_argument(
        "--issuer",
        type=Path,
        help="explicit intermediate CA certificate PEM signing the CRL (verified against --ca)",
    )
    parser.add_argument("--management-issuer-crl", type=Path,
                        help="root-issued DER list for a management client intermediate (--issuer)")
    parser.add_argument("--target", required=True, type=Path, help="explicitly configured destination CRL path")
    parser.add_argument(
        "--format",
        required=True,
        choices=FORMATS,
        help="target encoding: der (server/ingress/Rust), pem (Node), or pem-bundle (Python/Harbor router)",
    )
    parser.add_argument(
        "--initial",
        action="store_true",
        help="create --target when absent (fails if --target already exists)",
    )
    parser.add_argument("--min-crl-number", type=int, help="require candidate CRL number >= N")
    parser.add_argument(
        "--min-validity-seconds",
        type=int,
        default=0,
        help="require nextUpdate to remain valid for strictly more than N seconds (default: 0)",
    )
    parser.add_argument(
        "--max-clock-skew-seconds",
        type=int,
        default=0,
        help="maximum allowed seconds lastUpdate may lie ahead of current time (default: 0)",
    )
    parser.add_argument(
        "--now",
        help="override current UTC time (Unix seconds or ISO-8601 UTC) for deterministic checks",
    )
    parser.add_argument(
        "--mode",
        help="octal file permissions for target (default: preserve existing mode, or 0600 with --initial)",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="verify candidate, anti-rollback, and preflight checks without writing --target",
    )
    parser.add_argument(
        "--expect-valid-cert",
        action="append",
        default=[],
        type=Path,
        help="certificate PEM that must verify as not revoked under the candidate CRL (repeatable)",
    )
    parser.add_argument(
        "--expect-revoked-cert",
        action="append",
        default=[],
        type=Path,
        help="certificate PEM that must be valid without CRL and revoked under the candidate CRL (repeatable)",
    )
    parser.add_argument("--purpose", choices=PURPOSES, help="OpenSSL leaf purpose (sslclient for management)")
    parser.add_argument("--hostname", help="expected server DNS name for leaf or listener TLS preflight")
    parser.add_argument(
        "--chain",
        type=Path,
        help="listener certificate chain PEM for hybrid TLS + CRL preflight (reuses check_listener_tls.py)",
    )
    parser.add_argument("--key", type=Path, help="listener private key PEM matching --chain")
    parser.add_argument("--openssl", type=str, help="path to OpenSSL executable")
    parser.add_argument("--json", action="store_true", help="print result summary as JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        summary = publish_crl(
            crl_path=args.crl,
            ca_path=args.ca,
            target_path=args.target,
            fmt=args.format,
            issuer_path=args.issuer,
            management_issuer_crl=args.management_issuer_crl,
            initial=args.initial,
            min_crl_number=args.min_crl_number,
            min_validity_seconds=args.min_validity_seconds,
            max_clock_skew_seconds=args.max_clock_skew_seconds,
            now=parse_now(args.now),
            mode=parse_mode(args.mode) if args.mode is not None else None,
            check_only=args.check_only,
            expect_valid=args.expect_valid_cert,
            expect_revoked=args.expect_revoked_cert,
            purpose=args.purpose,
            hostname=args.hostname,
            chain_path=args.chain,
            key_path=args.key,
            openssl=args.openssl,
            quiet=args.json,
        )
    except PublishError as error:
        parser.exit(1, f"CRL publish failed: {error}\n")

    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        verb = "Verified" if args.check_only else "Published"
        prev = "none" if summary["previous_crl_number"] is None else str(summary["previous_crl_number"])
        print(
            f"{verb} {summary['format']} CRL for {summary['target']}: "
            f"crl_number={summary['crl_number']} (previous={prev}), "
            f"revoked={summary['revoked_count']}, "
            f"last_update={summary['last_update']}, "
            f"next_update={summary['next_update']}, "
            f"output_sha256={summary['output_sha256']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
