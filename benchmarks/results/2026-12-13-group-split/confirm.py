"""Repeat the least certain four-writer disk result with longer trials."""
import run


def schedule():
    for i in range(12):
        for size in (("large", "small") if i % 4 < 2 else ("small", "large")):
            for arm in (("base", "buffer") if i % 2 == 0 else ("buffer", "base")):
                yield i, "disk", size, 4, 2048, arm


if __name__ == "__main__":
    import gzip
    import sys
    from pathlib import Path
    if sys.argv[1:] == ["--review"]:
        import review
        review.schedule = schedule
        review.ARMS = ("base", "buffer")
        with gzip.open(Path(__file__).with_name("confirm.jsonl.gz"), "rt") as stream:
            review.report(*review.load(stream))
    else:
        run.execute(schedule())
