"""Replay the recorded checks without running Docker. Run with normal Python."""
import json
from pathlib import Path

if not __debug__:
    raise SystemExit("Run without -O")

ROOT = Path(__file__).parent
NEW = "f336bf6593a4bda507bb3be878e157b8609203c5a16f49d50fb1a8d61b1b5c9a"
OLD = {
    "0.8.0": "2744a18d65e1249b1cacb2fb77763ab270044b88da759f35ba9144579e87472d",
    "0.9.0": "60f1d0c1f1ffc544a6a0d77db87e9e983a7423e8ad91bfd705fba4fcf4f8e9b6",
}

for version, digest in OLD.items():
    log = (ROOT / f"recovery-{version}.log").read_text()
    assert "Ran 2 tests" in log and "\nOK\n" in log
    body = log[log.index('{\n  "released_sha256"'):]
    crash, seed, restore = map(json.loads, body.strip().rsplit("\n", 2))
    assert crash["released_sha256"] == seed["server"] == digest
    assert crash["candidate_sha256"] == restore["server"] == NEW
    assert seed["status"] == restore["status"] == "pass"
    assert seed["phase"] == "create" and restore["phase"] == "verify"
    assert seed["refused"] == 0 and restore["refused"] == 6
    assert seed["archives"] == restore["archives"] and len(seed["archives"]) == 4
    assert [r["project"] for r in crash["results"]] == ["ordinary", "economy"]
    for row, count in zip(crash["results"], (2, 1)):
        assert row["signal"] == row["candidate_signal"] == row["visible_signal"] == "SIGKILL"
        assert row["observed_revision"] == row["recovered_revision"] == 3
        assert row["linux_xattrs_checked"] == count and row["preserved_unchanged"] is True
        for field, n in (("last_value", 7 if row["project"] == "economy" else 5), ("candidate_sql_revision", 2)):
            assert len(row[field]) == n and len(set(row[field].values())) == 1

    expected = []
    for worker, sha in (("released", digest), ("candidate", NEW)):
        expected.append(f"SHA-256 {sha}")
        for route in ("direct", "old-ingress", "new-ingress"):
            expected.append(f"Worker {worker} {route}")
            supported = worker == "candidate" and route != "old-ingress"
            result = "supported" if supported else "rejected"
            for profile in ("ordinary", "economy"):
                expected.extend([
                    f"PASS {profile} released SDKs",
                    f"PASS {profile} batch {result} Python + Node + Rust",
                    f"PASS {profile} current SDKs",
                ])
    steps = "seed upgrade old-reader-upgrade reclaim old-reader-reclaim rollback"
    expected.extend(f"PASS storage {step}" for step in steps.split())
    lines = (ROOT / f"matrix-{version}.log").read_text().splitlines()
    assert lines[5:] == expected, version

sdk = (ROOT / "sdks.log").read_text()
assert "Ran 2 tests" in sdk and "Ran 47 tests" in sdk and sdk.count("\nOK\n") == 2
assert "ℹ pass 25" in sdk and "ℹ skipped 0" in sdk and "ℹ fail 0" in sdk
normal = json.loads(sdk[sdk.index('{\n  "binary"'):])
pressure = json.loads((ROOT / "pressure.json").read_text())
for report in (normal, pressure):
    assert report["binary"] == NEW and 0 < report["peak_bytes"] <= 512 * 2**20
    assert all(int(report["memory_events"][k]) == 0 for k in ("oom", "oom_kill", "oom_group_kill"))
    assert [r["project"] for r in report["results"]] == [f"t{i}" for i in range(8)]
    for r in report["results"]:
        assert [(host, epoch) for host, epoch, pid in r["starts"]] == [
            ("alpha", 1), ("beta", 2), ("alpha", 3), ("alpha", 3), ("alpha", 3)
        ]

ack = busy = 0
for i, r in enumerate(pressure["results"]):
    assert len(r["overload"]) == 2
    for j, sample in enumerate(r["overload"]):
        assert sample["noisy_project"] == f"t{j}"
        assert sample["attempted"] == sample["verified"] == (84 if i == j else 12)
        assert sample["acknowledged"] + sample["busy"] == sample["verified"]
        assert 0 < sample["busy"] < 84 if i == j else sample["busy"] == 0
        ack += sample["acknowledged"]
        busy += sample["busy"]
    if i < 2:
        stall = r["stall"]
        assert stall["tenant"] == f"t{i}" and stall["neighbor"] == f"t{1-i}"
        assert stall["refused"] == "busy" and stall["recovered"] is True
print(f"Both upgrades passed. Harbor verified {ack} acknowledged and {busy} busy.")
