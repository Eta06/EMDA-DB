#!/usr/bin/env bash
# Run on a disposable Linux host with systemd, cgroup v2, OpenSSL and sudo.
set -Eeuo pipefail
trap 'printf "Isolation verification failed at line %s\n" "$LINENO" >&2' ERR

strict_hybrid_tls=false
profile=ordinary
binary_arg=''
openssl_bin=${OPENSSL:-openssl}
python3_bin=${PYTHON3:-python3}

scratch=''
alpha_unit=''
beta_unit=''
unit_file=''
live_mount=''

usage() {
    cat <<'USAGE'
Usage: systemd_project_isolation.sh [options] <emda-server-binary>

Options:
  --strict-hybrid-tls            Require X25519MLKEM768 + TLS_AES_256_GCM_SHA384
                                 and prove negotiated TLS parameters and
                                 classical-only / AES-128-only refusal.
  --profile <ordinary|economy|both>
                                 Project storage profile(s) to verify
                                 (default: ordinary).
  -h, --help                     Show this help message.

Environment:
  OPENSSL  OpenSSL executable to use (default: openssl).
  PYTHON3  Python 3 executable to use (default: python3).
USAGE
}

parse_args() {
    strict_hybrid_tls=false
    profile=ordinary
    binary_arg=''
    while (($# > 0)); do
        case "$1" in
            --strict-hybrid-tls)
                strict_hybrid_tls=true
                shift
                ;;
            --profile)
                if (($# < 2)); then
                    printf 'Missing value for --profile\n' >&2
                    return 2
                fi
                profile=$2
                shift 2
                ;;
            --profile=*)
                profile=${1#--profile=}
                shift
                ;;
            -h|--help)
                usage
                exit 0
                ;;
            --)
                shift
                if (($# != 1)) || [[ -n "$binary_arg" ]]; then
                    printf 'Pass exactly one Linux emda-server binary\n' >&2
                    return 2
                fi
                binary_arg=$1
                shift
                ;;
            -*)
                printf 'Unknown option: %s\n' "$1" >&2
                return 2
                ;;
            *)
                if [[ -n "$binary_arg" ]]; then
                    printf 'Unexpected extra argument: %s\n' "$1" >&2
                    return 2
                fi
                binary_arg=$1
                shift
                ;;
        esac
    done
    case "$profile" in
        ordinary|economy|both) ;;
        *)
            printf 'Unsupported profile: %s (expected ordinary, economy, or both)\n' "$profile" >&2
            return 2
            ;;
    esac
    if [[ -z "$binary_arg" ]]; then
        printf 'pass the Linux emda-server binary\n' >&2
        return 2
    fi
}

resolve_profiles() {
    case "$1" in
        ordinary|economy)
            printf '%s\n' "$1"
            ;;
        both)
            printf 'ordinary\neconomy\n'
            ;;
        *)
            printf 'Unsupported profile: %s\n' "$1" >&2
            return 2
            ;;
    esac
}

binary_sha256() {
    local path=$1 digest=''
    if command -v sha256sum >/dev/null 2>&1; then
        digest=$(sha256sum -- "$path" | awk '{print $1}')
    elif command -v shasum >/dev/null 2>&1; then
        digest=$(shasum -a 256 -- "$path" | awk '{print $1}')
    else
        digest=$("$python3_bin" - "$path" <<'DIGEST'
import hashlib
import sys

hasher = hashlib.sha256()
with open(sys.argv[1], "rb") as handle:
    for chunk in iter(lambda: handle.read(65536), b""):
        hasher.update(chunk)
print(hasher.hexdigest())
DIGEST
)
    fi
    if [[ ! "$digest" =~ ^[0-9a-f]{64}$ ]]; then
        printf 'Failed to compute SHA-256 digest for %s\n' "$path" >&2
        return 1
    fi
    printf '%s\n' "$digest"
}

cleanup() {
    local units=()
    if [[ -n "$alpha_unit" ]]; then
        units+=("$alpha_unit")
    fi
    if [[ -n "$beta_unit" ]]; then
        units+=("$beta_unit")
    fi
    if ((${#units[@]} > 0)); then
        sudo -n systemctl stop "${units[@]}" || true
        sudo -n systemctl clean --what=state "${units[@]}" || true
    fi
    if [[ -n "$unit_file" ]]; then
        sudo -n rm -f "$unit_file" || true
        sudo -n systemctl daemon-reload || true
    fi
    if [[ -n "$live_mount" ]] && sudo -n test -d "$live_mount"; then
        sudo -n rmdir -- "$live_mount" || true
    fi
    if [[ -n "$scratch" ]]; then
        sudo -n rm -rf -- "$scratch" || true
    fi
    alpha_unit=''
    beta_unit=''
    unit_file=''
    live_mount=''
    scratch=''
}

wait_ready() {
    local unit=$1 port='' invocation=''
    for ((attempt=0; attempt<100; attempt++)); do
        invocation=$(sudo -n systemctl show -p InvocationID --value "$unit")
        port=$(sudo -n journalctl -q -u "$unit" "_SYSTEMD_INVOCATION_ID=$invocation" -o cat --no-pager | sed -n 's/^READY 127\.0\.0\.1:\([0-9]*\)$/\1/p' | tail -1)
        if [[ -n "$port" ]] && sudo -n systemctl is-active --quiet "$unit"; then
            printf '%s\n' "$port"
            return
        fi
        sleep 0.1
    done
    sudo -n journalctl -q -u "$unit" -o cat --no-pager >&2
    return 1
}

run_profile() {
    local repo=$1 binary=$2 digest=$3 run_profile_name=$4
    local suffix template alpha beta alpha_port beta_port
    local alpha_pid beta_pid alpha_uid beta_uid alpha_gid beta_gid
    local unit cgroup quota period alpha_store beta_store tuple
    local pid uid gid own neighbor own_unit neighbor_unit path
    local host_info systemd_version openssl_version server_version

    host_info=$(uname -srm)
    systemd_version=$(systemctl --version 2>/dev/null | head -n 1 || true)
    openssl_version=$("$openssl_bin" version 2>/dev/null | head -n 1 || true)
    server_version=$("$binary" --version 2>/dev/null | head -n 1 || true)
    printf 'Isolation run: profile=%s strict_hybrid_tls=%s binary_sha256=%s binary=%s\n' \
        "$run_profile_name" "$strict_hybrid_tls" "$digest" "$(basename -- "$binary")"
    printf 'Host: %s; systemd=%s; openssl=%s; server=%s\n' \
        "$host_info" "${systemd_version:-unknown}" "${openssl_version:-unknown}" "${server_version:-unknown}"

    scratch=$(sudo -n mktemp -d /opt/emda-isolation.XXXXXXXX)
    suffix=$(printf "%s" "${scratch##*.}" | tr "[:upper:]" "[:lower:]")
    template="emda-isolation-$suffix"
    alpha="alpha-$suffix"
    beta="beta-$suffix"
    alpha_unit="$template@$alpha.service"
    beta_unit="$template@$beta.service"
    unit_file="/run/systemd/system/$template@.service"
    live_mount="/run/$template-live"

    sudo -n chmod 0755 "$scratch"
    sudo -n install -m 0755 "$binary" "$scratch/emda-server"
    sed -e "s|/usr/local/bin/emda-server|$scratch/emda-server|" \
        -e "s|/etc/emda/projects/|$scratch/|" \
        -e "s|/run/emda-live|$live_mount|" \
        "$repo/deploy/systemd/emda-server@.service" | sudo -n tee "$unit_file" >/dev/null
    sed "s|/run/emda-live|$live_mount|" "$repo/deploy/systemd/emda-live.conf" \
        | sudo -n systemd-tmpfiles --create -

    # Keep both stores and the generated TLS credentials in private directories.
    for project in "$alpha" "$beta"; do
        sudo -n install -d -m 0700 "$scratch/$project"
        sudo -n install -d -m 0755 "$scratch/$project/live"
        sudo -n "$openssl_bin" req -x509 -newkey rsa:2048 -nodes -days 1 \
            -subj /CN=localhost -addext subjectAltName=DNS:localhost \
            -keyout "$scratch/$project/tls-key.pem" -out "$scratch/$project/tls-cert.pem" 2>/dev/null
        sudo -n "$python3_bin" - "$scratch" "$project" "$live_mount" "$run_profile_name" "$strict_hybrid_tls" <<'CONFIG'
import hashlib
import json
import os
import pathlib
import sys

ECONOMY_DATA_BYTES = 16 * 1024 * 1024


def build_config(project_name, live_mount, profile, strict_hybrid_tls):
    if profile not in {"ordinary", "economy"}:
        raise ValueError(f"unsupported profile: {profile}")
    project_spec = {
        "id": "app",
        "max_in_flight": 2,
        "data_log_bytes": 8192,
        "sql_log_bytes": 8192,
        "max_live_keys_per_store": 128,
    }
    if profile == "economy":
        project_spec["economy_data_bytes"] = ECONOMY_DATA_BYTES
    config = {
        "bind": "127.0.0.1:0",
        "data_root": "stores",
        "tls_cert": "tls-cert.pem",
        "tls_key": "tls-key.pem",
        "require_hybrid_kex": bool(strict_hybrid_tls),
        "max_connections": 8,
        "timeout_ms": 5000,
        "credentials_file": f"{live_mount}/credentials.json",
        "projects": [project_spec],
    }
    test_token = bytes([1 if project_name.startswith("alpha-") else 2]) * 32
    auth = {
        "projects": [{
            "id": "app",
            "credentials": [{
                "id": "operator",
                "role": "admin",
                "expires_unix_seconds": 4102444800,
                "token_sha256": hashlib.sha256(test_token).hexdigest(),
            }],
        }]
    }
    return config, auth


def main(argv):
    scratch, project, live_mount, profile, strict_flag = argv
    if strict_flag not in {"true", "false"}:
        raise ValueError(f"invalid strict flag: {strict_flag}")
    config, auth = build_config(project, live_mount, profile, strict_flag == "true")
    project_dir = pathlib.Path(scratch) / project
    os.umask(0o077)
    (project_dir / "server.json").write_text(json.dumps(config))
    policy = project_dir / "live" / "credentials.json"
    policy.write_text(json.dumps(auth))
    policy.chmod(0o644)


if __name__ == "__main__":
    main(sys.argv[1:])
CONFIG
    done

    sudo -n systemctl daemon-reload
    if ! sudo -n systemctl start "$alpha_unit" "$beta_unit"; then
        sudo -n journalctl -q -u "$alpha_unit" -u "$beta_unit" -o cat --no-pager >&2
        return 1
    fi

    alpha_port=$(wait_ready "$alpha_unit")
    beta_port=$(wait_ready "$beta_unit")

    sudo -n "$python3_bin" - "$scratch" "$alpha" "$alpha_port" "$beta" "$beta_port" "$alpha_unit" \
        "$run_profile_name" "$strict_hybrid_tls" "$openssl_bin" <<'CLIENT'
import json
import pathlib
import re
import socket
import ssl
import struct
import subprocess
import sys
import time

REQUIRED_TLS_VERSION = "TLSv1.3"
REQUIRED_TLS_GROUP = "X25519MLKEM768"
REQUIRED_TLS_SUITE = "TLS_AES_256_GCM_SHA384"
CLASSICAL_ONLY_GROUP = "X25519"
AES128_ONLY_SUITE = "TLS_AES_128_GCM_SHA256"
ECONOMY_DATA_BYTES = 16 * 1024 * 1024
HANDSHAKE_ALERT_REASONS = {
    "SSLV3_ALERT_HANDSHAKE_FAILURE",
    "TLS_ALERT_HANDSHAKE_FAILURE",
    "TLSV1_ALERT_HANDSHAKE_FAILURE",
}


def python_supports_strict_tls():
    return (
        hasattr(ssl.SSLContext, "set_groups")
        and hasattr(ssl.SSLContext, "set_ciphersuites")
        and hasattr(ssl.SSLSocket, "group")
    )


def normalize_alert_reason(reason):
    if reason in HANDSHAKE_ALERT_REASONS:
        return "TLS_ALERT_HANDSHAKE_FAILURE"
    return reason or "UNKNOWN_SSL_ERROR"


def parse_openssl_s_client_brief(output):
    if "CONNECTION ESTABLISHED" not in output:
        raise AssertionError("openssl s_client did not establish a TLS connection")
    fields = {}
    for line in output.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip().lower()] = value.strip()
    version = fields.get("protocol version", "")
    group = fields.get("negotiated tls1.3 group", "")
    suite = fields.get("ciphersuite", "")
    verification = fields.get("verification", "")
    peername = fields.get("verified peername", "")
    if verification != "OK":
        raise AssertionError(f"unexpected openssl certificate verification state: {verification!r}")
    if peername != "localhost":
        raise AssertionError(f"unexpected openssl verified peername: {peername!r}")
    if not group:
        raise AssertionError("openssl s_client output lacked Negotiated TLS1.3 group")
    return version, group, suite


def assert_openssl_handshake_refused(returncode, output, case):
    if returncode == 0 or "CONNECTION ESTABLISHED" in output:
        raise AssertionError(f"server unexpectedly accepted {case} TLS handshake")
    lowered = output.lower()
    if "alert handshake failure" in lowered or "ssl alert number 40" in lowered:
        return "TLS_ALERT_HANDSHAKE_FAILURE"
    raise AssertionError(
        f"{case} TLS probe failed without a server handshake failure alert "
        f"(rc={returncode})"
    )


def verify_strict_tls_python(port, cafile):
    ctx = ssl.create_default_context(cafile=str(cafile))
    ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.set_groups(REQUIRED_TLS_GROUP)
    ctx.set_ciphersuites(REQUIRED_TLS_SUITE)
    with socket.create_connection(("127.0.0.1", int(port)), timeout=5) as tcp:
        with ctx.wrap_socket(tcp, server_hostname="localhost") as conn:
            version = conn.version()
            group = conn.group() or ""
            suite = conn.cipher()[0] if conn.cipher() else ""
    if (version, group.upper(), suite) != (
        REQUIRED_TLS_VERSION,
        REQUIRED_TLS_GROUP,
        REQUIRED_TLS_SUITE,
    ):
        raise AssertionError(
            f"unexpected negotiated TLS parameters: version={version!r} "
            f"group={group!r} suite={suite!r}"
        )

    refusals = {}
    for case, offer_group, offer_suite in (
        ("classical-only", CLASSICAL_ONLY_GROUP, REQUIRED_TLS_SUITE),
        ("aes128-only", REQUIRED_TLS_GROUP, AES128_ONLY_SUITE),
    ):
        restricted = ssl.create_default_context(cafile=str(cafile))
        restricted.minimum_version = restricted.maximum_version = ssl.TLSVersion.TLSv1_3
        restricted.set_groups(offer_group)
        restricted.set_ciphersuites(offer_suite)
        with socket.create_connection(("127.0.0.1", int(port)), timeout=5) as tcp:
            try:
                with restricted.wrap_socket(tcp, server_hostname="localhost"):
                    raise AssertionError(f"server unexpectedly accepted {case} TLS handshake")
            except ssl.SSLError as error:
                if error.reason not in HANDSHAKE_ALERT_REASONS:
                    raise AssertionError(
                        f"{case} TLS probe failed with unexpected SSL reason: {error.reason!r}"
                    ) from error
                refusals[case] = normalize_alert_reason(error.reason)
    return {
        "protocol": version,
        "group": group,
        "suite": suite,
        "refusals": refusals,
        "verifier": "python-ssl",
    }


def verify_strict_tls_openssl(port, cafile, openssl_bin):
    base_cmd = [
        openssl_bin,
        "s_client",
        "-connect",
        f"127.0.0.1:{int(port)}",
        "-servername",
        "localhost",
        "-verify_hostname",
        "localhost",
        "-CAfile",
        str(cafile),
        "-verify_return_error",
        "-tls1_3",
        "-brief",
    ]
    positive = subprocess.run(
        [*base_cmd, "-groups", REQUIRED_TLS_GROUP, "-ciphersuites", REQUIRED_TLS_SUITE],
        input="",
        capture_output=True,
        text=True,
        timeout=10,
    )
    combined = (positive.stdout or "") + "\n" + (positive.stderr or "")
    if positive.returncode != 0:
        raise AssertionError(
            f"strict hybrid TLS probe via openssl s_client failed (rc={positive.returncode}); "
            "OpenSSL 3.5+ with X25519MLKEM768 or Python 3.15+ is required for --strict-hybrid-tls"
        )
    version, group, suite = parse_openssl_s_client_brief(combined)
    if (version, group.upper(), suite) != (
        REQUIRED_TLS_VERSION,
        REQUIRED_TLS_GROUP,
        REQUIRED_TLS_SUITE,
    ):
        raise AssertionError(
            f"unexpected negotiated TLS parameters: version={version!r} "
            f"group={group!r} suite={suite!r}"
        )

    refusals = {}
    for case, offer_group, offer_suite in (
        ("classical-only", CLASSICAL_ONLY_GROUP, REQUIRED_TLS_SUITE),
        ("aes128-only", REQUIRED_TLS_GROUP, AES128_ONLY_SUITE),
    ):
        probe = subprocess.run(
            [*base_cmd, "-groups", offer_group, "-ciphersuites", offer_suite],
            input="",
            capture_output=True,
            text=True,
            timeout=10,
        )
        probe_output = (probe.stdout or "") + "\n" + (probe.stderr or "")
        refusals[case] = assert_openssl_handshake_refused(probe.returncode, probe_output, case)
    return {
        "protocol": version,
        "group": group,
        "suite": suite,
        "refusals": refusals,
        "verifier": "openssl-s_client",
    }


def verify_strict_tls(port, cafile, openssl_bin, mode="auto"):
    if mode == "python":
        return verify_strict_tls_python(port, cafile)
    if mode == "openssl":
        return verify_strict_tls_openssl(port, cafile, openssl_bin)
    if mode != "auto":
        raise ValueError(f"unsupported verifier mode: {mode}")
    if python_supports_strict_tls():
        return verify_strict_tls_python(port, cafile)
    return verify_strict_tls_openssl(port, cafile, openssl_bin)


def send(scratch, project, port, token, operation, strict_hybrid_tls=False):
    ctx = ssl.create_default_context(cafile=str(pathlib.Path(scratch) / project / "tls-cert.pem"))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    if strict_hybrid_tls:
        ctx.maximum_version = ssl.TLSVersion.TLSv1_3
        if hasattr(ctx, "set_groups"):
            ctx.set_groups(REQUIRED_TLS_GROUP)
        if hasattr(ctx, "set_ciphersuites"):
            ctx.set_ciphersuites(REQUIRED_TLS_SUITE)
    request = json.dumps({
        "version": 1,
        "project": "app",
        "credential": "operator",
        "token": token,
        "operation": operation,
    }).encode()
    with socket.create_connection(("127.0.0.1", int(port)), timeout=3) as tcp:
        with ctx.wrap_socket(tcp, server_hostname="localhost") as conn:
            if strict_hybrid_tls:
                version = conn.version()
                suite = conn.cipher()[0] if conn.cipher() else ""
                assert version == REQUIRED_TLS_VERSION, f"expected {REQUIRED_TLS_VERSION}, got {version!r}"
                assert suite == REQUIRED_TLS_SUITE, f"expected {REQUIRED_TLS_SUITE}, got {suite!r}"
                if hasattr(conn, "group"):
                    group = (conn.group() or "").upper()
                    assert group == REQUIRED_TLS_GROUP, f"expected {REQUIRED_TLS_GROUP}, got {group!r}"
            conn.sendall(struct.pack("!I", len(request)) + request)
            with conn.makefile("rb") as response:
                length, = struct.unpack("!I", response.read(4))
                assert 0 < length <= 256 * 1024
                return json.loads(response.read(length))


def main(argv):
    scratch, alpha, alpha_port, beta, beta_port, alpha_unit, profile, strict_flag, openssl_bin = argv
    if profile not in {"ordinary", "economy"}:
        raise ValueError(f"unsupported profile: {profile}")
    if strict_flag not in {"true", "false"}:
        raise ValueError(f"invalid strict flag: {strict_flag}")
    strict_hybrid_tls = strict_flag == "true"

    if strict_hybrid_tls:
        for role, project, port in (("alpha", alpha, alpha_port), ("beta", beta, beta_port)):
            cafile = pathlib.Path(scratch) / project / "tls-cert.pem"
            proof = verify_strict_tls(port, cafile, openssl_bin)
            print(
                f"TLS proof (profile={profile} project={role}): "
                f"protocol={proof['protocol']} group={proof['group']} "
                f"suite={proof['suite']} verifier={proof['verifier']}"
            )
            for case in ("classical-only", "aes128-only"):
                print(
                    f"TLS refusal (profile={profile} project={role} case={case}): "
                    f"rejected reason={proof['refusals'][case]} verifier={proof['verifier']}"
                )

    def call(project, port, token, operation):
        return send(scratch, project, port, token, operation, strict_hybrid_tls=strict_hybrid_tls)

    key = {"op": "kv_get", "key": "probe"}
    put = {"op": "kv_put", "key": "probe", "value_hex": "abcd"}
    assert call(alpha, alpha_port, "01" * 32, put) == {"ok": True, "result": None}
    assert call(beta, beta_port, "02" * 32, key) == {"ok": True, "result": None}
    assert call(beta, beta_port, "01" * 32, key) == {"ok": False, "error": "unauthorized"}
    assert call(alpha, alpha_port, "01" * 32, key) == {"ok": True, "result": "abcd"}
    usage = {"op": "project_usage"}
    alpha_usage = call(alpha, alpha_port, "01" * 32, usage)["result"]
    beta_usage = call(beta, beta_port, "02" * 32, usage)["result"]
    assert call(beta, beta_port, "01" * 32, usage) == {"ok": False, "error": "unauthorized"}
    for role, project_usage in (("alpha", alpha_usage), ("beta", beta_usage)):
        if profile == "economy":
            economy_data = project_usage.get("economy_data")
            assert economy_data is not None, f"{role}: missing economy_data in economy profile"
            assert economy_data["limit_bytes"] == ECONOMY_DATA_BYTES
            assert economy_data["used_bytes"] > 0
        else:
            assert project_usage.get("economy_data") is None, f"{role}: unexpected economy_data in ordinary profile"
        worker = project_usage["worker"]
        assert worker["user_cpu_microseconds"] + worker["system_cpu_microseconds"] > 0
        assert worker["resident_bytes"] > 1_000_000
        assert worker["peak_resident_bytes"] > 1_000_000
    print(
        f"Isolated systemd workers reported CPU time and resident memory "
        f"(profile={profile} alpha_rss_bytes={alpha_usage['worker']['resident_bytes']} "
        f"beta_rss_bytes={beta_usage['worker']['resident_bytes']})"
    )

    project_dir = pathlib.Path(scratch) / alpha
    policy = project_dir / "live" / "credentials.json"
    rotate = subprocess.run(
        [
            str(pathlib.Path(scratch) / "emda-server"),
            "keys",
            str(project_dir / "server.json"),
            "--policy-file",
            str(policy),
            "rotate",
            "app",
            "operator",
            "4102444800",
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    new_token = rotate.stdout.strip()
    assert re.fullmatch(r"[0-9a-f]{64}", new_token), "rotated credential did not match expected format"
    subprocess.run(["systemctl", "reload", alpha_unit], check=True)
    deadline = time.monotonic() + 3
    while call(alpha, alpha_port, new_token, key) != {"ok": True, "result": "abcd"}:
        assert time.monotonic() < deadline, "systemd reload did not publish the new key"
        time.sleep(0.02)
    assert call(alpha, alpha_port, "01" * 32, key) == {"ok": False, "error": "unauthorized"}
    assert call(beta, beta_port, "02" * 32, key) == {"ok": True, "result": None}


if __name__ == "__main__":
    main(sys.argv[1:])
CLIENT

    alpha_pid=$(sudo -n systemctl show -p MainPID --value "$alpha_unit")
    beta_pid=$(sudo -n systemctl show -p MainPID --value "$beta_unit")
    alpha_uid=$(awk '$1 == "Uid:" {print $2}' "/proc/$alpha_pid/status")
    beta_uid=$(awk '$1 == "Uid:" {print $2}' "/proc/$beta_pid/status")
    alpha_gid=$(awk '$1 == "Gid:" {print $2}' "/proc/$alpha_pid/status")
    beta_gid=$(awk '$1 == "Gid:" {print $2}' "/proc/$beta_pid/status")
    if [[ "$alpha_uid" -le 0 || "$beta_uid" -le 0 || "$alpha_uid" == "$beta_uid" ]]; then
        printf 'Expected distinct unprivileged project users, got %s and %s\n' "$alpha_uid" "$beta_uid" >&2
        return 1
    fi
    for unit in "$alpha_unit" "$beta_unit"; do
        cgroup=$(sudo -n systemctl show -p ControlGroup --value "$unit")
        [[ $(cat "/sys/fs/cgroup$cgroup/memory.max") == 536870912 ]]
        [[ $(cat "/sys/fs/cgroup$cgroup/pids.max") == 48 ]]
        read -r quota period <"/sys/fs/cgroup$cgroup/cpu.max"
        [[ "$quota" == "$period" && "$quota" != max ]]
    done

    alpha_store="/var/lib/emda-$alpha/stores/app/data/records.log"
    beta_store="/var/lib/emda-$beta/stores/app/data/records.log"
    for tuple in \
        "$alpha_pid:$alpha_uid:$alpha_gid:$alpha_store:$beta_store:$alpha_unit:$beta_unit" \
        "$beta_pid:$beta_uid:$beta_gid:$beta_store:$alpha_store:$beta_unit:$alpha_unit"; do
        IFS=: read -r pid uid gid own neighbor own_unit neighbor_unit <<<"$tuple"
        runner=(sudo -n nsenter --mount="/proc/$pid/ns/mnt" -- setpriv
            --reuid="$uid" --regid="$gid" --clear-groups)
        # Open the files so the kernel applies the same ACL checks as the server.
        "${runner[@]}" /usr/bin/head -c 1 -- "$own" >/dev/null
        "${runner[@]}" /usr/bin/head -c 1 -- "$live_mount/credentials.json" >/dev/null
        if "${runner[@]}" /bin/test -w "$live_mount/credentials.json"; then
            echo "Project UID $uid can modify its operator-owned credentials" >&2
            return 1
        fi
        "${runner[@]}" /usr/bin/head -c 1 -- "/run/credentials/$own_unit/tls-key.pem" >/dev/null
        "${runner[@]}" /usr/bin/head -c 1 -- "/run/credentials/$own_unit/server.json" >/dev/null
        for path in "$neighbor" "/run/credentials/$neighbor_unit/tls-key.pem" "/run/credentials/$neighbor_unit/server.json"; do
            if "${runner[@]}" /usr/bin/head -c 1 -- "$path" >/dev/null 2>&1; then
                echo "Project UID $uid can read another project's store or credentials" >&2
                return 1
            fi
        done
    done
    sudo -n test ! -e "$live_mount/credentials.json"
    printf 'Verified project UIDs, access boundaries, cgroup limits and credential reload (profile=%s strict_hybrid_tls=%s binary_sha256=%s)\n' \
        "$run_profile_name" "$strict_hybrid_tls" "$digest"
    cleanup
}

main() {
    parse_args "$@"
    local binary repo digest run_profile_name
    local -a selected_profiles=()
    binary=$(realpath "$binary_arg")
    if [[ ! -x "$binary" ]]; then
        printf 'emda-server binary is not executable: %s\n' "$binary" >&2
        return 1
    fi
    repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
    digest=$(binary_sha256 "$binary")
    while IFS= read -r run_profile_name; do
        if [[ -n "$run_profile_name" ]]; then
            selected_profiles+=("$run_profile_name")
        fi
    done < <(resolve_profiles "$profile")
    trap cleanup EXIT
    for run_profile_name in "${selected_profiles[@]}"; do
        run_profile "$repo" "$binary" "$digest" "$run_profile_name"
    done
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
