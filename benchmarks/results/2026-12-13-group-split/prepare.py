"""Export the four source trees into a new disposable build directory."""
import gzip
from pathlib import Path
import re
import subprocess
import sys

dest = Path(sys.argv[1]).resolve()
previous = Path(__file__).resolve().parent.parent / "2026-12-13-group-encoding"
patch = gzip.decompress((previous / "candidate.patch.gz").read_bytes()).decode()
group, _, record = re.split(r"(?m)^diff --git ", patch)[1:]
header, *hunks = re.split(r"(?m)^@@ ", group)
encoding = [h for h in hunks if "record::encode_header" in h]
assert len(encoding) == 1
for arm in ("base", "keys", "buffer", "both"):
    root = dest / arm
    root.mkdir()
    data = subprocess.check_output(["git", "archive", "bc1f0c13", "Cargo.toml", "Cargo.lock",
                                    "examples", "src", "tests/fixtures"])
    subprocess.run(["tar", "xf", "-"], input=data, cwd=root, check=True)
    if arm != "base":
        parts = [h for h in hunks if arm == "both" or (h in encoding) == (arm == "buffer")]
        change = "diff --git " + header + "".join("@@ " + h for h in parts)
        if arm != "keys":
            change += "diff --git " + record
        subprocess.run(["git", "apply", "-"], input=change.encode(), cwd=root, check=True)
    if arm in ("keys", "both"):
        test = root / "src/checkpoint_store/commit/group/tests.rs"
        test.write_text(test.read_text().replace("key: key.to_vec(),", "key: Arc::from(key),"))
    (root / "build.sh").write_bytes((previous / "build.sh").read_bytes())
