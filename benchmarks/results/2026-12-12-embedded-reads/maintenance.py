"""Follow run.py with the same fixtures and two separately built executables."""
import run

if __name__ == "__main__":
    folder = run.HERE / "fixtures" / "economy"
    if not (folder / "store" / "checkpoint.selection").is_file():
        raise SystemExit("prepare with run.py first")
    for profile in (None, 1, 0):
        for variant in ("baseline", "candidate", "candidate", "baseline"):
            run.BINARY = run.HERE / variant
            run.run(folder, "economy", 64, profile, "read-base")
