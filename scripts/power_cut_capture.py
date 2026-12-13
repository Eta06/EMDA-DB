"""Read a Linux test host's metadata without touching the worker or its data.

Run before and after the supervised cut, from the worker's mount namespace.
The caller identifies the live server PID and store. An open log cannot prove
the project-to-endpoint mapping or that a power interruption occurred.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid


FIELDS = frozenset("boot_id binary_sha256 machine kernel device model firmware "
                   "write_cache filesystem mount_options log_inode".split())
NVME = re.compile(r"/dev/(nvme[0-9]+)n[1-9][0-9]*(?:p([1-9][0-9]*))?")
# Reject unrecognized options rather than copying arbitrary mount parameters
# (including path names, security labels or credentials) to the observer.
OPTION = re.compile(
    r"rw|sync|async|dirsync|mand|nomand|(?:no)?(?:atime|diratime|relatime|lazytime|"
    r"exec|suid|dev|discard|acl|user_xattr|barrier|delalloc|journal_checksum|"
    r"auto_da_alloc|mballoc|block_validity|init_itable|quota|iversion)|strictatime|"
    r"nosymfollow|seclabel|journal_async_commit|data=(?:ordered|journal|writeback)|"
    r"errors=(?:continue|remount-ro|panic)|barrier=[01]|"
    r"(?:commit|stripe|inode_readahead_blks|max_batch_time|min_batch_time|resuid|resgid"
    r"|init_itable|journal_ioprio)=[0-9]+"
)


def require(ok):
    if not ok:
        raise ValueError("invalid or unsupported host capture")


def validate_capture(obj):
    require(isinstance(obj, dict) and obj.keys() == FIELDS)
    for value in obj.values():
        require(isinstance(value, str) and value == value.strip()
                and re.fullmatch(r"[ -~]{1,1024}", value))
    boot = uuid.UUID(obj["boot_id"])
    require(str(boot) == obj["boot_id"] and boot.int)
    require(re.fullmatch(r"[0-9a-f]{64}", obj["binary_sha256"]))
    require(re.fullmatch(r"[1-9][0-9]{0,19}", obj["log_inode"]) and int(obj["log_inode"]) < 2**64)
    require(NVME.fullmatch(obj["device"]) and obj["filesystem"] == "ext4")
    require(obj["write_cache"] in ("write through", "write back"))
    require(re.fullmatch(r"[a-zA-Z0-9._+~-]+", obj["kernel"]))
    options = obj["mount_options"].split(",")
    require("rw" in options and all(OPTION.fullmatch(opt) for opt in options))


def parse_capture(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs))
        return obj

    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    validate_capture(obj)
    return obj


def open_log_inode(process, directory):
    # Compare device and inode, never read log contents or export fd paths.
    path = directory / "records.log"
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and info.st_dev == directory.stat().st_dev)
    for fd in (process / "fd").iterdir():
        try:
            current = fd.stat()
        except FileNotFoundError:
            # An unrelated descriptor may close during enumeration.
            continue
        if os.path.samestat(current, info):
            require(os.path.samestat(path.lstat(), info))
            return str(info.st_ino)
    raise ValueError("worker does not have the expected log open")


def mount_for(directory, device, mountinfo):
    # A visible child mount takes precedence over its parent. Refuse stacked
    # mounts at that point and same-device aliases along the path.
    matches = []
    for line in mountinfo.read_text().splitlines():
        pre, separator, post = line.partition(" - ")
        fields = pre.split()
        fs = post.split()
        require(separator and len(fields) >= 6 and len(fs) == 3)
        point = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4]))
        require(point.is_absolute())
        if point == directory or point in directory.parents:
            matches.append((point, fields, fs))
    require(matches)
    point, fields, (filesystem, source, flags) = max(matches, key=lambda item: len(item[0].parts))
    require(sum(p == point for p, _, _ in matches) == 1)
    require(sum(f[2] == device for _, f, _ in matches) == 1)
    require(fields[2] == device and fields[3] == "/" and filesystem == "ext4")
    require("rw" in fields[5].split(",") and "rw" in flags.split(","))
    options = ",".join(dict.fromkeys(fields[5].split(",") + flags.split(",")))
    return fields[0], point, source, options


def capture(pid, store, *, proc=Path("/proc"), sysfs=Path("/sys")):
    require(re.fullmatch(r"[1-9][0-9]*", str(pid)))
    process = proc / str(pid)
    directory = Path(store).resolve(strict=True)
    original = directory.stat()
    require(stat.S_ISDIR(original.st_mode))
    device = f"{os.major(original.st_dev)}:{os.minor(original.st_dev)}"

    def snapshot():
        require((proc / "self/ns/mnt").samefile(process / "ns/mnt"))
        require((proc / "self/root").samefile(process / "root"))
        require(os.path.samestat(original, directory.stat()))
        return mount_for(directory, device, process / "mountinfo"), open_log_inode(process, directory)

    def attr(path):
        return path.read_text(encoding="ascii").strip()

    # Pin the executable and recheck the PID directory after sampling.
    with (process / "exe").open("rb") as binary:
        pid_stat = process.stat()
        mount = snapshot()
        (_, point, source, options), inode = mount
        block = (sysfs / "dev/block" / device).resolve(strict=True)
        name = "/dev/" + block.name
        match = NVME.fullmatch(name)
        require(match and attr(block / "dev") == device)
        require(source == name or (source == "/dev/root" and point == Path("/")))
        namespace = block
        if match[2]:
            namespace = block.parent
            require(attr(block / "partition") == match[2] and block.name == namespace.name + "p" + match[2])
        controller = namespace.parent
        require(controller.name == match[1] and controller.parent.name == "nvme")
        require(block.is_relative_to((sysfs / "devices").resolve(strict=True)))
        require(not block.is_relative_to(sysfs / "devices/virtual"))
        digest = hashlib.sha256()
        before = os.fstat(binary.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_size > 0)
        for chunk in iter(lambda: binary.read(1024 * 1024), b""):
            digest.update(chunk)
        result = dict(
            boot_id=attr(proc / "sys/kernel/random/boot_id"), binary_sha256=digest.hexdigest(),
            machine=attr(proc / "device-tree/model").removesuffix("\0"),
            kernel=attr(proc / "sys/kernel/osrelease"), device=name, model=attr(controller / "model"),
            firmware=attr(controller / "firmware_rev"), write_cache=attr(namespace / "queue/write_cache"),
            filesystem="ext4", mount_options=options, log_inode=inode,
        )
        after = (process / "exe").stat()
        require(os.path.samestat(before, after) and binary.tell() == before.st_size == after.st_size
                and before.st_ctime_ns == after.st_ctime_ns)
        require(os.path.samestat(pid_stat, process.stat()) and snapshot() == mount)
    validate_capture(result)
    return result


def main(argv):
    if len(argv) != 2:
        print("usage: power_cut_capture.py SERVER_PID STORE_DIRECTORY", file=sys.stderr)
        return 2
    try:
        require(sys.platform == "linux")
        print(json.dumps(capture(*argv), sort_keys=True))
    except (OSError, ValueError, RuntimeError):
        print("Host capture failed. Check PID, open data log, permissions and direct NVMe ext4 mount.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
