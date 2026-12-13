"""Record or verify a bounded KV drill from a separate surviving TLS client."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdk/python"))
import emda_db as sdk

MAX_GROUPS = 2048
MAX_ORACLE_BYTES = 256 + 3 * MAX_GROUPS * 2 * 128
MAX_REPORT_BYTES = 16384
PROJECT = re.compile(r"durability-test-[a-z0-9-]{1,32}")
PROFILES = ("ordinary", "economy")


class ObserverError(Exception):
    """Only fixed, non-sensitive diagnostics may reach the console."""


def require(test, message):
    if not test:
        raise ObserverError(message)


@dataclass(frozen=True)
class Run:
    project: str
    profile: str
    run_id: str
    groups: int
    atomic: bool = False

    def __post_init__(self):
        require(PROJECT.fullmatch(self.project) and self.profile in PROFILES,
                "expected a disposable test project and profile")
        require(re.fullmatch("[0-9a-f]{32}", self.run_id) and 1 <= self.groups <= MAX_GROUPS,
                "invalid run ID or group count")

    def header(self):
        version = 2 if self.atomic else 1
        body = f"emda-observer-v{version} {self.project} {self.profile} {self.run_id} {self.groups}".encode()
        return body + b" " + hashlib.sha256(body).hexdigest().encode() + b"\n"

    def operation(self, index):
        group, step = divmod(index, 3)
        key = f"observer/{self.run_id}/{group:04d}/{'keep' if step == 0 else 'remove'}"
        value = hashlib.shake_256(key.encode()).digest(1024)
        return (key, value, None) if step == 2 else (key, None, value)

    def changes(self, index):
        """Every tuple in this intent shares one outcome."""
        change = self.operation(index)
        if self.atomic and index % 3 == 1:
            keep, _, initial = self.operation(index - 1)
            replacement = hashlib.shake_256(b"replace/" + keep.encode()).digest(1024)
            return ((keep, initial, replacement), change)
        return (change,)

    def event(self, kind, index):
        body = f"{kind} {index}".encode()
        checksum = hashlib.sha256(self.header() + body).hexdigest().encode()
        return body + b" " + checksum + b"\n"


@contextmanager
def oracle(path, *, create):
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "oracle directory must be private and owned by this user")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND if create else os.O_RDONLY
        fd = os.open(path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
        with os.fdopen(fd, "ab" if create else "rb", buffering=0) as journal:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and info.st_nlink == 1 and not info.st_mode & 0o077, "unsafe oracle file")
            fcntl.flock(fd, (fcntl.LOCK_EX if create else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            if create:
                os.fsync(directory)
            yield journal
    finally:
        os.close(directory)


def private_bytes(path, maximum=MAX_REPORT_BYTES):
    with oracle(path, create=False) as stream:
        data = stream.read(maximum + 1)
        require(0 < len(data) <= maximum, "empty or oversized evidence file")
        return data


def append(journal, line):
    require(journal.write(line) == len(line), "short oracle write")
    os.fsync(journal.fileno())


@dataclass(frozen=True)
class History:
    run: Run
    acks: int
    stop: str
    truncated: bool = False
    # Live recorder diagnostic only. The journal stores just the outcome.
    reason: str = field(default="", compare=False)

    @property
    def batch_acks(self):
        # The second request of each v2 group is a batch.
        return (self.acks + 1) // 3 if self.run.atomic else 0


def read_history(journal):
    header = journal.readline(256)
    try:
        tag, project, profile, run_id, groups, _ = header.decode("ascii").split()
        run = Run(project, profile, run_id, int(groups), atomic=tag == "emda-observer-v2")
    except ValueError:
        raise ObserverError("invalid oracle header") from None
    require(header == run.header(), "invalid oracle header")
    # Only a strict prefix of a valid next line may be treated as a torn tail.
    # A partial intent could not have passed the pre-dispatch fsync.
    for index in range(3 * run.groups):
        intent = journal.readline(128)
        expected = run.event("intent", index)
        if intent != expected:
            require(expected.startswith(intent), "invalid or out-of-order intent")
            return History(run, index, "stopped", bool(intent))
        reply = journal.readline(128)
        if reply == run.event("ack", index):
            continue
        if reply == run.event("refused", index):
            require(not journal.read(1), "data after refusal")
            return History(run, index, "refused")
        if reply == run.event("unknown", index):
            require(not journal.read(1), "data after unknown outcome")
            return History(run, index, "unknown")
        require(any(run.event(kind, index).startswith(reply) for kind in ("ack", "refused", "unknown")),
                "invalid or out-of-order outcome")
        return History(run, index, "unknown", bool(reply))
    require(not journal.read(1), "data after completed run")
    return History(run, run.groups * 3, "complete")


def check_profile(session, profile):
    usage = session.project_usage()
    require(isinstance(usage, dict) and isinstance(usage.get("data"), dict)
            and isinstance(usage.get("sql"), dict), "invalid project usage")
    if profile == "economy":
        require(isinstance(usage.get("economy_data"), dict), "expected economy project")
    else:
        require("economy_data" not in usage, "expected ordinary project")


def record(session, run, path, *, digest=None):
    def persist(journal, line):
        append(journal, line)
        if digest is not None:
            digest.update(line)

    check_profile(session, run.profile)
    require(session.kv_keys(limit=1) == {"keys": [], "next_after": None}, "expected empty KV project")
    with oracle(path, create=True) as journal:
        persist(journal, run.header())
        for index in range(3 * run.groups):
            changes = run.changes(index)
            key, before, after = changes[0]
            persist(journal, run.event("intent", index))
            try:
                if len(changes) > 1:
                    session.kv_put_many([(k, value) for k, _, value in changes])
                elif after is None:
                    session.kv_compare_delete(key, before)
                else:
                    session.kv_compare_put(key, None, after)
            except sdk.ConnectError:
                reason = "before_send"
                outcome = "refused"  # SDK guarantees no dispatch
            except sdk.ServerError as error:
                reason = "server"
                outcome = "refused" if error.code in {
                    "busy", "forbidden", "unauthorized", "invalid_request", "invalid_operation",
                    "conflict", "rate_limited", "unsupported_version",
                } else "unknown"
            except (sdk.ResponseUnknownError, OSError) as error:
                cause = error.__cause__ if isinstance(error, sdk.ResponseUnknownError) else error
                reason = "transport" if isinstance(cause, (EOFError, OSError)) else "invalid_reply"
                outcome = "unknown"
            else:
                outcome = "ack"
            persist(journal, run.event(outcome, index))
            if outcome != "ack":
                return History(run, index, outcome, reason=reason)
    return History(run, run.groups * 3, "complete")


def verify(session, history):
    run = history.run
    check_profile(session, run.profile)
    states = {}
    for index in range(3 * run.groups):
        for key, before, after in run.changes(index):
            if index < history.acks:
                states[key] = (after,)
            elif index == history.acks and history.stop == "unknown":
                states[key] = (before, after)
            else:
                states.setdefault(key, (None,))
    live = set()
    ambiguous = None
    for key, allowed in states.items():
        value = session.kv_get(key)
        require(value in allowed, f"unexpected bytes or absence at {key}")
        if value is not None:
            live.add(key)
        if len(allowed) == 2:
            state = "before" if value == allowed[0] else "after"
            require(ambiguous is None or ambiguous == state, "partial atomic write")
            ambiguous = state
    # Bound enumeration to the point-checked keys. Reject foreign or missing keys.
    cursor = None
    remaining = live.copy()
    while True:
        page = session.kv_keys(after=cursor, limit=128)
        for key in page["keys"]:
            require(key in remaining, "unexpected key in KV listing")
            remaining.remove(key)
        cursor = page["next_after"]
        if cursor is None:
            break
    require(not remaining, "KV listing omitted a live key")
    return dict(present=len(live), absent=len(states) - len(live), ambiguous_state=ambiguous)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("record", "verify"))
    parser.add_argument("--disposable-target", action="store_true", required=True)
    for flag in ("host", "server-name", "credential", "project"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--ca-file", type=Path, required=True)
    parser.add_argument("--oracle", type=Path, required=True)
    parser.add_argument("--host-capture", type=Path, help="private host metadata file to hash before connecting")
    parser.add_argument("--binary-sha256", help="independent worker digest required with --host-capture")
    parser.add_argument("--atomic", action="store_true", help="record a v2 overwrite/insert batch per group")
    parser.add_argument("--groups", type=int, help=f"record only, 1–{MAX_GROUPS} groups of three writes")
    parser.add_argument("--journal-sha256", help="verify only, expected digest from the independent record report")
    args = parser.parse_args(argv)
    if (args.host_capture is None) != (args.binary_sha256 is None) or (
            args.binary_sha256 is not None and not re.fullmatch("[a-f0-9]{64}", args.binary_sha256)):
        parser.error("--host-capture and a lowercase --binary-sha256 must be supplied together")
    if args.host_capture is not None and args.action == "verify" and args.journal_sha256 is None:
        parser.error("verify with --host-capture requires --journal-sha256")
    if args.journal_sha256 is not None and (
            args.action != "verify" or not re.fullmatch("[a-f0-9]{64}", args.journal_sha256)):
        parser.error("--journal-sha256 requires verify and a lowercase SHA-256 digest")
    if not PROJECT.fullmatch(args.project):
        parser.error("use a dedicated durability-test- project")
    if args.action == "record" and (args.groups is None or not 1 <= args.groups <= MAX_GROUPS):
        parser.error(f"record requires --groups between 1 and {MAX_GROUPS}")
    if args.action == "verify" and args.atomic:
        parser.error("verify uses the workload in the journal")
    if args.action == "verify" and args.groups is not None:
        parser.error("verify uses the recorded group count")
    return args


def main(argv=None):
    args = parse_args(argv)
    capture = private_bytes(args.host_capture) if args.host_capture else None
    if capture is not None:
        if __package__:
            from .power_cut_capture import parse_capture
        else:
            from power_cut_capture import parse_capture
        try:
            metadata = parse_capture(capture)
        except (ValueError, RecursionError):
            raise ObserverError("invalid host capture") from None
        require(metadata["binary_sha256"] == args.binary_sha256, "wrong worker binary in host capture")
    token = os.environ.pop("EMDA_OBSERVER_TOKEN", None) or getpass.getpass("Disposable project token: ")
    client = sdk.Client(host=args.host, port=args.port, server_name=args.server_name,
                        project=args.project, credential=args.credential, token=token,
                        ca_file=args.ca_file, timeout=5)
    details = {}
    digest = hashlib.sha256()
    if args.action == "record":
        run = Run(args.project, args.profile, secrets.token_hex(16), args.groups, atomic=args.atomic)
        with client.open_session() as session:
            history = record(session, run, args.oracle, digest=digest)
        details["record_reason"] = history.reason or "complete"
        success = history.stop == "complete"
    else:
        with oracle(args.oracle, create=False) as journal:
            # Parse exactly the bytes we hash. Bound memory even for a damaged file.
            maximum = MAX_ORACLE_BYTES
            data = journal.read(maximum + 1)
            require(len(data) <= maximum, "oversize oracle")
            digest.update(data)
            require(args.journal_sha256 is None or digest.hexdigest() == args.journal_sha256,
                    "oracle differs from independent record digest")
            history = read_history(io.BytesIO(data))
            run = history.run
            require((args.project, args.profile) == (run.project, run.profile), "wrong project or profile")
            with client.open_session() as session:
                details = verify(session, history)
        details["journal_digest_pinned"] = args.journal_sha256 is not None
        success = history.acks > 0
    if run.atomic:
        details["atomic_batches_acknowledged"] = history.batch_acks
    if capture is not None:
        details["host_capture_sha256"] = hashlib.sha256(capture).hexdigest()
    print(json.dumps(dict(action=args.action, project=run.project, profile=run.profile,
                          run_id=run.run_id, journal_sha256=digest.hexdigest(),
                          planned=3 * run.groups, acknowledged=history.acks,
                          stop=history.stop, truncated_tail=history.truncated, **details)))
    return 0 if success else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ObserverError as error:
        sys.exit(str(error))
    except (OSError, ValueError, sdk.ServerError, sdk.ConnectError, sdk.ResponseUnknownError):
        sys.exit("Observer stopped. Check the local oracle, TLS settings and disposable project.")
