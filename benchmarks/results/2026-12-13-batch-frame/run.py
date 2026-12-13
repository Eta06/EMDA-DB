"""Run from the repository root with baseline server, candidate server and fixed Rust client paths."""
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path("sdk/python").resolve()))
from test_conditional_kv import _ServerFixture, _TOKENS

baseline, candidate, client = sys.argv[1:]
for trial, arm in enumerate("abbabaabbaababba"):
    os.environ["EMDA_SERVER"] = baseline if arm == "a" else candidate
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
            out = subprocess.check_output([client], input=inputs, text=True, timeout=60)
            for line in out.splitlines():
                print(trial, project, arm, line, flush=True)
