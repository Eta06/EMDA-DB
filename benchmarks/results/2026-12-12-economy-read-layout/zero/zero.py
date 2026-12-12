"""Follow-up. Reuse the same SQLite and reclaimed inline data directories."""
from lab import invoke

for trial, order in enumerate(("ABDC", "BCAD", "CDBA", "DACB")):
    for arm in order:
        if arm == "A":
            invoke("sqlite", "read-base", arm=arm, trial=trial)
        else:
            invoke("inline", "read-base", arm=arm, trial=trial,
                   block={"B": 8, "C": 16, "D": 4}[arm], cache=0)
