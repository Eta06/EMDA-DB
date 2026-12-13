"""Independent two-arm repeat without any preallocation."""
import json
from probe import trial

for i in range(6):
    for size in ((110, 4142, 65582) if i % 2 == 0 else (65582, 4142, 110)):
        for arm in (("control", "hint") if i % 2 == 0 else ("hint", "control")):
            print(json.dumps(trial(size, arm, count=1536), separators=(",", ":")), flush=True)
