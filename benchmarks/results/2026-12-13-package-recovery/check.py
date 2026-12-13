"""Check the archived recovery evidence from the experiment directory."""
import hashlib
import json
from pathlib import Path


def require(ok, label):
    if not ok:
        raise ValueError(label)


def read(name):
    return json.loads(Path(name).read_text())


info = read("BUILD-INFO.json")
require(info["commit"] == Path("source").read_text().split()[0], "source")
for source, target in [("linux", "mac"), ("mac", "linux")]:
    sent = read(source + "-create.json")
    got = read(target + "-verify.json")
    require(sent["status"] == got["status"] == "pass", "status")
    require(sent["phase"] == "create" and got["phase"] == "verify", "phase")
    require(sent["archives"] == got["archives"] and len(sent["archives"]) == 4, "archives")
    require(got["refused"] == 6 and got["new_witness"] == ("v2" if target == "mac" else None), "restore")
    require(sent["server"] == read(source + "-verify.json")["server"], "per-host binary")
require(read("linux-create.json")["server"] == info["binary_sha256"], "packaged server")

expected = {(p, t) for p in ("ordinary", "economy") for t in (8, 37, 96)}
total = 0
for line in Path("observer.jsonl").read_text().splitlines():
    row = json.loads(line)
    profile, trigger = row["profile"], row["trigger"]
    expected.remove((profile, trigger))
    require(row["binary"] == info["binary_sha256"] and row["signal"] == 9, "kill target")
    require(row["action"] == "verify" and row["stop"] == "unknown" and
            row["record_reason"] == "transport" and row["journal_digest_pinned"] is True, "verification")
    data = Path(f"receipt/{profile}-{trigger}/oracle").read_bytes()
    require(hashlib.sha256(data).hexdigest() == row["journal_sha256"], "observer journal")
    count = sum(line.startswith(b"ack ") for line in data.splitlines())
    require(trigger <= count == row["acknowledged"] < row["planned"], "receipt count")
    require(row["present"] + row["absent"] == 256 and not row["truncated_tail"], "checked keys")
    total += count
require(not expected, "missing trials")
print(f"Two transfers, twelve refusals, six interruptions, {total} acknowledged mutations")
