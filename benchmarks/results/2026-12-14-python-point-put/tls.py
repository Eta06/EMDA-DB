from pathlib import Path
from writes import measure, participant

builds = {label: participant(Path(__file__).parent / label, label) for label in "AB"}
if builds["A"][2] != builds["B"][2]:
    raise ValueError("expected identical servers")
for pair in range(8):
    for label in ("BA" if pair % 2 else "AB"):
        measure(builds[label], label, pair)
