"""Run from the repository root with EMDA_SERVER pointing to a release build."""
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path("sdk/python").resolve()))
from test_conditional_kv import _ServerFixture, _TOKENS

if not os.environ.get("EMDA_SERVER"):
    raise SystemExit("Set EMDA_SERVER")
clients = dict(zip("ab", sys.argv[1:], strict=True))
fx = _ServerFixture()
config = json.loads(fx.config_path.read_text())
for project in config["projects"]:
    project["data_log_bytes"] = 2 << 20
fx.config_path.write_text(json.dumps(config))
with fx:
    for project in ("ordinary", "economy"):
        with fx.client(project, "writer").open_session() as writer:
            for size, count in [(64, 64), (1984, 64), (32512, 4)]:
                for i in range(count):
                    writer.kv_put(f"k/{size}/{i}", bytes((j+i) % 256 for j in range(size)))
        inputs = json.dumps(dict(port=fx.port, project=project, ca=str(fx.cert),
                                 token=_TOKENS[project, "reader"]))
        for arm in "abbabaab":
            out = subprocess.check_output([clients[arm]], input=inputs, text=True, timeout=60)
            for line in out.splitlines():
                print(project, arm, line, flush=True)
