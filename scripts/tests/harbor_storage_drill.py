#!/usr/bin/env python3
"""Qualify Harbor fencing with disposable QEMU and kernel NBD storage."""

import argparse
import errno
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[2]
TERM_PROVIDER = ROOT / "deploy" / "harbor" / "term_provider.py"
PROJECT = "storage-drill"
BLOCK = 4096
MIB = 1 << 20
WORKER_UIDS = {"alpha": 61101, "beta": 61102}
STORAGE_GID = 61100
OLD_OFFSET = MIB
STALE_OFFSET = 2 * MIB
NEW_OFFSET = 3 * MIB
REVOCATION_ERRNOS = {errno.EIO, errno.ENOTCONN, errno.ESHUTDOWN, errno.ENXIO, errno.ENODEV}


class DrillError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise DrillError(message)


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path, value):
    temporary = path.with_name(path.name + ".next")
    temporary.unlink(missing_ok=True)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(value, output, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path):
    with path.open("r", encoding="utf-8") as source:
        value = json.load(source)
    require(isinstance(value, dict), f"Invalid JSON object in {path}")
    return value


def initial_placement(runtime):
    path = runtime / "placement.json"
    if not path.exists():
        write_json(path, {"project": PROJECT, "epoch": 0, "owner": None, "active": False})


def placement(runtime):
    value = read_json(runtime / "placement.json")
    require(set(value) == {"project", "epoch", "owner", "active"}
            and value["project"] == PROJECT
            and type(value["epoch"]) is int and 0 <= value["epoch"] < 1 << 63
            and (value["owner"] is None or value["owner"] in WORKER_UIDS)
            and type(value["active"]) is bool, "Invalid local placement")
    return value


def response(state):
    return {"epoch": state["epoch"], "owner": state["owner"], "active": state["active"]}


def qemu_command(runtime, worker):
    qemu = shutil.which("qemu-nbd")
    require(qemu is not None, "qemu-nbd is not installed")
    return [qemu, f"--socket={runtime / 'endpoints' / worker / 'volume.sock'}",
            "--persistent", "--shared=8", "--format=raw", "--cache=none",
            str(runtime / "volume.raw")]


def process_identity(pid, proc_root=Path("/proc")):
    directory = proc_root / str(pid)
    command = [part.decode("utf-8") for part in
               (directory / "cmdline").read_bytes().split(b"\0") if part]
    fields = (directory / "stat").read_text().rpartition(") ")[2].split()
    require(len(fields) > 19, "Short process stat record")
    return command, fields[0], int(fields[19])


def process_matches(record, proc_root=Path("/proc")):
    try:
        command, state, start_time = process_identity(record["pid"], proc_root)
    except (FileNotFoundError, ProcessLookupError):
        return False
    return command == record["command"] and start_time == record["start_time"] and state != "Z"


def gateway_record(runtime):
    record = read_json(runtime / "gateway.json")
    require(set(record) == {"owner", "pid", "start_time", "command"}
            and record["owner"] in WORKER_UIDS
            and type(record["pid"]) is int and record["pid"] > 0
            and type(record["start_time"]) is int and record["start_time"] > 0
            and record["command"] == qemu_command(runtime, record["owner"]),
            "Invalid local gateway record")
    return record


def stop_gateway(runtime, expected_worker=None):
    path = runtime / "gateway.json"
    try:
        record = gateway_record(runtime)
    except FileNotFoundError:
        return False
    worker = record["owner"]
    require(expected_worker is None or worker == expected_worker,
            "Refusing to stop a different worker gateway")
    if process_matches(record):
        os.kill(record["pid"], signal.SIGKILL)
        deadline = time.monotonic() + 5
        while process_matches(record):
            require(time.monotonic() < deadline, "Gateway did not stop after SIGKILL")
            time.sleep(0.02)
    socket = runtime / "endpoints" / worker / "volume.sock"
    socket.unlink(missing_ok=True)
    path.unlink()
    fsync_directory(runtime)
    return True


def start_gateway(runtime, worker):
    require(worker in WORKER_UIDS, "Unknown gateway worker")
    path = runtime / "gateway.json"
    if path.exists():
        record = gateway_record(runtime)
        if process_matches(record):
            require(record["owner"] == worker, "Another worker gateway is still active")
            return
        stop_gateway(runtime)
    setpriv = shutil.which("setpriv")
    require(setpriv is not None, "setpriv is not installed")
    command = qemu_command(runtime, worker)
    socket = runtime / "endpoints" / worker / "volume.sock"
    socket.unlink(missing_ok=True)
    log = (runtime / f"{worker}.qemu.log").open("ab", buffering=0)
    process = None
    try:
        process = subprocess.Popen([
            setpriv, f"--reuid={WORKER_UIDS[worker]}", f"--regid={WORKER_UIDS[worker]}",
            f"--groups={STORAGE_GID}", "--no-new-privs", *command,
        ], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
           preexec_fn=lambda: os.umask(0o077))
        deadline = time.monotonic() + 5
        while not socket.exists():
            require(process.poll() is None, f"QEMU gateway exited with status {process.returncode}")
            require(time.monotonic() < deadline, "QEMU gateway startup deadline expired")
            time.sleep(0.02)
        info = socket.lstat()
        require(stat.S_ISSOCK(info.st_mode) and info.st_uid == WORKER_UIDS[worker]
                and not info.st_mode & 0o077, "QEMU gateway socket has unsafe ownership or permissions")
        _, state, start_time = process_identity(process.pid)
        require(state != "Z", "QEMU gateway exited during startup")
        write_json(path, {"owner": worker, "pid": process.pid,
                          "start_time": start_time, "command": command})
        deadline = time.monotonic() + 5
        while process_matches(gateway_record(runtime)):
            if endpoint_probe("root", runtime, worker) == 0:
                return
            require(time.monotonic() < deadline, "QEMU gateway did not accept a connection")
            time.sleep(0.02)
        raise DrillError("QEMU gateway stopped during startup")
    except Exception:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        path.unlink(missing_ok=True)
        socket.unlink(missing_ok=True)
        raise
    finally:
        log.close()


def validate_request(request, actions):
    require(isinstance(request, dict)
            and set(request) == {"action", "project", "worker", "epoch", "previous"}
            and request["action"] in actions and request["project"] == PROJECT
            and type(request["epoch"]) is int and 0 < request["epoch"] < 1 << 63
            and request["worker"] in WORKER_UIDS and request["previous"] in (None, *WORKER_UIDS),
            "Invalid local storage request")


def retire(runtime, request):
    validate_request(request, {"retire"})
    require(request["previous"] is None, "Retirement cannot name a replacement")
    state = placement(runtime)
    require(state["epoch"] == request["epoch"] and state["owner"] == request["worker"],
            "Retirement does not match the current owner and epoch")
    stop_gateway(runtime, request["worker"])
    state["active"] = False
    write_json(runtime / "placement.json", state)
    return response(state)


def operate_backend(runtime, request):
    validate_request(request, {"inspect", "claim", "ensure", "sleep"})
    state = placement(runtime)
    action = request["action"]
    if action == "inspect":
        return response(state)
    if action == "claim":
        already_claimed = (state["epoch"] == request["epoch"]
                           and state["owner"] == request["worker"])
        require(already_claimed or (state["epoch"] + 1 == request["epoch"]
                                    and state["owner"] == request["previous"]),
                "Claim does not follow the recorded placement")
        if not already_claimed:
            if state["owner"] is not None:
                stop_gateway(runtime, state["owner"])
            state.update(epoch=request["epoch"], owner=request["worker"], active=False)
        else:
            stop_gateway(runtime, state["owner"])
            state["active"] = False
    else:
        require(state["epoch"] == request["epoch"] and state["owner"] == request["worker"],
                "Storage operation does not match the recorded placement")
        if action == "ensure":
            start_gateway(runtime, request["worker"])
            state["active"] = True
        else:
            stop_gateway(runtime, request["worker"])
            state["active"] = False
    write_json(runtime / "placement.json", state)
    return response(state)


def endpoint_command(runtime, target):
    return str(runtime / "endpoints" / target / "volume.sock")


def endpoint_probe(identity, runtime, target):
    code = """import json, socket, sys
s = socket.socket(socket.AF_UNIX)
s.settimeout(2)
try:
    s.connect(sys.argv[1])
except OSError as error:
    print(json.dumps({'errno': error.errno}))
else:
    print(json.dumps({'errno': 0}))
finally:
    s.close()
"""
    if identity == "root":
        command = [sys.executable, "-c", code, endpoint_command(runtime, target)]
    else:
        setpriv = shutil.which("setpriv")
        require(setpriv is not None, "setpriv is not installed")
        command = [setpriv, f"--reuid={WORKER_UIDS[identity]}",
                   f"--regid={WORKER_UIDS[identity]}", "--clear-groups", "--no-new-privs",
                   sys.executable, "-c", code, endpoint_command(runtime, target)]
    result = subprocess.run(command, text=True, capture_output=True, timeout=4, check=False)
    require(result.returncode == 0, "Endpoint probe could not execute")
    answer = json.loads(result.stdout)
    require(set(answer) == {"errno"} and (answer["errno"] is None or type(answer["errno"]) is int),
            "Invalid endpoint probe response")
    return answer["errno"]


def check_endpoint(identity, runtime, target, expected):
    actual = endpoint_probe(identity, runtime, target)
    require(actual == expected,
            f"Unexpected {identity} to {target} endpoint result: {actual}, expected {expected}")
    return {"identity": identity, "endpoint": target,
            "result": "connected" if actual == 0 else errno.errorcode.get(actual, str(actual))}


def make_wrapper(runtime, name, mode):
    path = runtime / name
    content = (f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(Path(__file__).resolve()))} "
               f"{mode} --runtime {shlex.quote(str(runtime))}\n")
    path.write_text(content, encoding="utf-8")
    path.chmod(0o700)
    return path


def provider_call(runtime, request, expected=True):
    command = [sys.executable, str(TERM_PROVIDER), str(runtime / "provider"),
               str(runtime / "backend"), "--claim-fence", str(runtime / "retire"),
               "--timeout", "15"]
    result = subprocess.run(command, input=json.dumps(request), text=True,
                            capture_output=True, timeout=20, check=False)
    if not expected:
        require(result.returncode != 0, "Stale controller term was accepted")
        return None
    require(result.returncode == 0,
            f"Harbor term provider rejected {request['action']}: {result.stderr.strip()}")
    answer = json.loads(result.stdout)
    require(answer == response(placement(runtime)) | {"controller_term": request["controller_term"]},
            "Term provider and local backend disagree")
    return answer


def request(action, worker, epoch, term, previous=None):
    return {"action": action, "project": PROJECT, "worker": worker, "epoch": epoch,
            "controller_term": term, "previous": previous}


def device_name(path):
    match = re.fullmatch(r"/dev/(nbd[0-9]+)", str(path))
    require(match is not None, "Only /dev/nbdN devices are allowed")
    return match[1]


def device_in_use(device):
    sysfs = Path("/sys/block") / device_name(device)
    try:
        if (sysfs / "pid").read_text().strip():
            return True
        return int((sysfs / "size").read_text()) != 0
    except FileNotFoundError:
        return False


def check_device(device):
    device = Path(device)
    name = device_name(device)
    info = device.stat()
    require(stat.S_ISBLK(info.st_mode), f"{device} is not a block device")
    require(os.major(info.st_rdev) == 43, f"{device} does not have the NBD major number")
    sysfs = Path("/sys/block") / name
    require(sysfs.is_dir() and int((sysfs / "size").read_text()) == 0,
            f"{device} has a configured size")
    require(not device_in_use(device), f"{device} already has an NBD client")
    require(not any((sysfs / "holders").iterdir()), f"{device} has block-device holders")
    identity = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
    mounts = Path("/proc/self/mountinfo").read_text().splitlines()
    require(all(line.split()[2] != identity for line in mounts), f"{device} is mounted")
    fd = os.open(device, os.O_RDWR | os.O_EXCL | os.O_NONBLOCK)
    os.close(fd)
    return device


def prepare_devices(explicit):
    if not Path("/sys/module/nbd").exists():
        modprobe = shutil.which("modprobe")
        require(modprobe is not None, "modprobe is required to load the NBD module")
        subprocess.run([modprobe, "nbd", "nbds_max=8", "max_part=0"], check=True)
    candidates = [Path(item) for item in explicit] if explicit else sorted(
        (path for path in Path("/dev").glob("nbd[0-9]*")
         if re.fullmatch(r"nbd[0-9]+", path.name)),
        key=lambda path: int(path.name[3:]))
    selected = []
    for candidate in candidates:
        try:
            selected.append(check_device(candidate))
        except (DrillError, OSError):
            if explicit:
                raise
        if len(selected) == 2:
            break
    require(len(selected) == 2 and selected[0] != selected[1],
            "Two unused /dev/nbdN devices are required; load nbd with nbds_max=8 on a disposable VM")
    return selected


def connect_device(runtime, worker, device, image_bytes, connected):
    nbd_client = shutil.which("nbd-client")
    require(nbd_client is not None, "nbd-client is not installed")
    check_device(device)
    # Linux can still be releasing the exclusive probe when netlink attaches.
    # This disposable VM has no other NBD users. Never retry a failed attach.
    time.sleep(0.5)
    try:
        result = subprocess.run([nbd_client, "-t", "10", "-b", str(BLOCK), "-unix",
                                 endpoint_command(runtime, worker), str(device)],
                                text=True, capture_output=True, timeout=8, check=False)
    finally:
        if device_in_use(device):
            connected.add(device)
    require(result.returncode == 0, f"Could not connect {device}: {result.stderr.strip()}")
    connected.add(device)
    name = device_name(device)
    deadline = time.monotonic() + 5
    while int((Path("/sys/block") / name / "size").read_text()) * 512 != image_bytes:
        require(time.monotonic() < deadline, "NBD device did not publish the expected size")
        time.sleep(0.02)
    return os.open(device, os.O_RDWR | os.O_SYNC)


def disconnect_device(device, connected):
    if device not in connected:
        return
    nbd_client = shutil.which("nbd-client")
    result = subprocess.run([nbd_client, "-d", str(device)], text=True,
                            capture_output=True, timeout=5, check=False)
    deadline = time.monotonic() + 5
    while device_in_use(device):
        require(time.monotonic() < deadline,
                f"NBD device did not disconnect: {result.stderr.strip()}")
        time.sleep(0.02)
    connected.remove(device)


def write_sync(fd, payload, offset):
    written = os.pwrite(fd, payload, offset)
    require(written == len(payload), "Short NBD write")
    os.fsync(fd)


def expect_revoked_write(fd, payload, offset):
    deadline = time.monotonic() + 10
    last_errno = None
    while True:
        try:
            write_sync(fd, payload, offset)
        except OSError as error:
            require(error.errno in REVOCATION_ERRNOS,
                    f"Unexpected post-fence write error: {error}")
            last_errno = error.errno
            return errno.errorcode.get(last_errno, str(last_errno))
        require(time.monotonic() < deadline, "Old NBD writer still acknowledges writes")
        time.sleep(0.05)


def marker(label, run_id):
    prefix = f"EMDA-HARBOR-{label}-{run_id}\n".encode("ascii")
    require(len(prefix) < BLOCK, "Marker exceeds its block")
    return prefix + bytes((index % 251) + 1 for index in range(BLOCK - len(prefix)))


def read_block(fd, offset):
    data = os.pread(fd, BLOCK, offset)
    require(len(data) == BLOCK, "Short NBD read")
    return data


def initialize_runtime(runtime, image_mib):
    runtime.chmod(0o711)
    (runtime / "provider").mkdir(mode=0o700)
    for worker, uid in WORKER_UIDS.items():
        endpoint = runtime / "endpoints" / worker
        endpoint.mkdir(parents=True, mode=0o700)
        os.chown(endpoint, uid, uid)
        endpoint.chmod(0o700)
    image = runtime / "volume.raw"
    fd = os.open(image, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o660)
    with os.fdopen(fd, "wb", buffering=0) as output:
        output.truncate(image_mib * MIB)
        os.fsync(output.fileno())
    os.chown(image, 0, STORAGE_GID)
    image.chmod(0o660)
    fsync_directory(runtime)
    initial_placement(runtime)
    make_wrapper(runtime, "backend", "backend")
    make_wrapper(runtime, "retire", "retire")


def cleanup(runtime, devices, descriptors, connected):
    errors = []
    for fd in list(descriptors.values()):
        try:
            os.close(fd)
        except OSError as error:
            errors.append(str(error))
    descriptors.clear()
    for device in devices:
        try:
            disconnect_device(device, connected)
        except (OSError, subprocess.SubprocessError, DrillError) as error:
            errors.append(str(error))
    try:
        stop_gateway(runtime)
    except (OSError, subprocess.SubprocessError, DrillError) as error:
        errors.append(str(error))
    require(not errors, "Cleanup failed: " + "; ".join(errors))


def run_drill(args):
    require(platform.system() == "Linux", "The storage qualification drill requires Linux")
    require(os.geteuid() == 0, "Run the storage qualification drill as root in a disposable VM")
    require(TERM_PROVIDER.is_file(), "Harbor term provider is missing")
    for executable in ("qemu-nbd", "nbd-client", "setpriv"):
        require(shutil.which(executable) is not None, f"{executable} is not installed")
    work_directory = args.work_directory.resolve(strict=True)
    require(work_directory.is_dir(), "Work directory must be an existing directory")
    devices = prepare_devices(args.device)
    with tempfile.TemporaryDirectory(prefix="emda-harbor-storage-", dir=work_directory) as temporary:
        runtime = Path(temporary)
        descriptors = {}
        connected = set()
        try:
            initialize_runtime(runtime, args.image_mib)
            run_id = secrets.token_hex(16)
            old_marker = marker("OLD-ACKNOWLEDGED", run_id)
            stale_marker = marker("STALE-MUST-BE-ABSENT", run_id)
            new_marker = marker("NEW-OWNER", run_id)
            checks = {"endpoint_access": []}

            provider_call(runtime, request("claim", "alpha", 1, 100))
            provider_call(runtime, request("ensure", "alpha", 1, 100))
            descriptors["alpha"] = connect_device(runtime, "alpha", devices[0],
                                                  args.image_mib * MIB, connected)
            require(read_block(descriptors["alpha"], STALE_OFFSET) == bytes(BLOCK),
                    "Disposable image did not start empty")
            write_sync(descriptors["alpha"], old_marker, OLD_OFFSET)
            require(read_block(descriptors["alpha"], OLD_OFFSET) == old_marker,
                    "Initial writer could not read its acknowledged block")
            checks["endpoint_access"].append(check_endpoint("alpha", runtime, "alpha", 0))
            checks["endpoint_access"].append(check_endpoint("beta", runtime, "alpha", errno.EACCES))
            provider_call(runtime, request("fence", "alpha", 1, 99), expected=False)
            require((runtime / "provider" / f"{PROJECT}.term").read_text() == "100\n",
                    "Stale initial request changed the provider term")
            write_sync(descriptors["alpha"], old_marker, OLD_OFFSET)
            checks["stale_initial_controller_rejected"] = True

            provider_call(runtime, request("claim", "beta", 2, 101, "alpha"))
            checks["old_writer_revoked"] = expect_revoked_write(
                descriptors["alpha"], stale_marker, STALE_OFFSET)
            checks["endpoint_access"].append(check_endpoint("alpha", runtime, "alpha", errno.ENOENT))
            os.close(descriptors.pop("alpha"))
            disconnect_device(devices[0], connected)
            try:
                reconnect = subprocess.run([
                    shutil.which("nbd-client"), "-t", "3", "-b", str(BLOCK), "-unix",
                    endpoint_command(runtime, "alpha"), str(devices[0]),
                ], text=True, capture_output=True, timeout=5, check=False)
            finally:
                if device_in_use(devices[0]):
                    connected.add(devices[0])
            require(reconnect.returncode != 0 and not device_in_use(devices[0]),
                    "Old writer reconnected to its retired endpoint")
            checks["old_writer_reconnect_refused"] = True

            provider_call(runtime, request("ensure", "beta", 2, 101))
            checks["endpoint_access"].append(check_endpoint("alpha", runtime, "beta", errno.EACCES))
            checks["endpoint_access"].append(check_endpoint("beta", runtime, "beta", 0))
            descriptors["beta"] = connect_device(runtime, "beta", devices[1],
                                                 args.image_mib * MIB, connected)
            require(read_block(descriptors["beta"], OLD_OFFSET) == old_marker,
                    "Replacement did not recover the acknowledged block")
            require(read_block(descriptors["beta"], STALE_OFFSET) == bytes(BLOCK),
                    "A rejected old-writer block reached storage")
            write_sync(descriptors["beta"], new_marker, NEW_OFFSET)
            require(read_block(descriptors["beta"], NEW_OFFSET) == new_marker,
                    "Replacement could not read its new block")
            checks["replacement_read_old_bytes"] = True
            checks["rejected_write_absent"] = True
            checks["replacement_write_read"] = True
            provider_call(runtime, request("sleep", "beta", 2, 100), expected=False)
            require((runtime / "provider" / f"{PROJECT}.term").read_text() == "101\n",
                    "Stale replacement request changed the provider term")
            write_sync(descriptors["beta"], new_marker, NEW_OFFSET)
            checks["stale_replacement_controller_rejected"] = True
            provider_call(runtime, request("sleep", "beta", 2, 101))
            os.close(descriptors.pop("beta"))
            disconnect_device(devices[1], connected)

            with (runtime / "volume.raw").open("rb", buffering=0) as image:
                require(read_block(image.fileno(), OLD_OFFSET) == old_marker,
                        "Raw image lost the initial write")
                require(read_block(image.fileno(), STALE_OFFSET) == bytes(BLOCK),
                        "Raw image contains the rejected write")
                require(read_block(image.fileno(), NEW_OFFSET) == new_marker,
                        "Raw image lost the replacement write")
            checks["raw_image_durable_readback"] = True
            return {"schema": 1, "project": PROJECT, "image_bytes": args.image_mib * MIB,
                    "kernel": platform.release(), "devices": [str(device) for device in devices],
                    "checks": checks}
        finally:
            cleanup(runtime, devices, descriptors, connected)


def backend_main(args, retire_only=False):
    try:
        require(platform.system() == "Linux" and os.geteuid() == 0,
                "The local storage backend must run as root on Linux")
        runtime = args.runtime.resolve(strict=True)
        require(runtime.is_dir() and runtime.name.startswith("emda-harbor-storage-"),
                "Invalid local storage runtime directory")
        incoming = sys.stdin.buffer.read(8193)
        require(len(incoming) <= 8192, "Storage request exceeds its limit")
        request_value = json.loads(incoming)
        answer = retire(runtime, request_value) if retire_only else operate_backend(runtime, request_value)
        print(json.dumps(answer, sort_keys=True), flush=True)
        return 0
    except (DrillError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Local storage operation failed: {error}", file=sys.stderr)
        return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run", help="run the privileged disposable Linux drill")
    run_parser.add_argument("--work-directory", type=Path, default=Path("/var/tmp"),
                            help="existing parent for the temporary raw image")
    run_parser.add_argument("--image-mib", type=int, default=16, choices=range(16, 65),
                            metavar="16..64")
    run_parser.add_argument("--device", action="append", default=[],
                            help="unused /dev/nbdN device; supply exactly two to disable discovery")
    for name, help_text in (("backend", "internal storage backend entry point"),
                            ("retire", "internal storage retirement entry point")):
        backend_parser = subparsers.add_parser(name, help=help_text)
        backend_parser.add_argument("--runtime", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "run":
            require(not args.device or len(args.device) == 2,
                    "Supply either zero or exactly two --device options")
            print(json.dumps(run_drill(args), indent=2, sort_keys=True))
            return 0
        return backend_main(args, args.command == "retire")
    except (DrillError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Harbor storage drill failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
