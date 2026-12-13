"""Run inside the disposable Linux build directory on disk-backed storage."""
import itertools
import json
import os
from pathlib import Path
import subprocess

KEYS = 2048
ENGINES = ("emda", "economy", "sqlite")
BINARY = Path("target/release/examples/durable_kv_write_bench")


def schedule():
    cells = list(itertools.product((1, 4), (1, 8, 32)))
    for index, order in enumerate(itertools.permutations(ENGINES)):
        for clients, batch in cells[index:] + cells[:index]:
            engines = list(order)
            if batch == 1:
                # Alternate the two economy APIs in adjacent trials.
                engines.insert(engines.index("economy") + index % 2, "economy-point")
            for engine in engines:
                yield engine, clients, KEYS // (clients * batch), batch


if __name__ == "__main__":
    os.environ["TMPDIR"] = str(Path.cwd())
    for args in schedule():
        row = subprocess.check_output([BINARY, *map(str, args), "--scale"])
        print(json.dumps(json.loads(row), separators=(",", ":")), flush=True)
