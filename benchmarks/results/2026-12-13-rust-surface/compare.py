"""Compare generated declarations and implementation headers on Rust 1.100.x."""
from collections import Counter, defaultdict
from hashlib import sha256
import html
from pathlib import Path
import re

HEADER = re.compile(r'<(pre|h[1-6]) class="(rust item-decl|code-header)">(.*?)</\1>', re.S)
TAGS = re.compile(r'<[^>]*>')
LINKS = re.compile(r'<a [^>]*title="([^"]+)"')
FEATURES = ("none", "packed-sql", "remote-client", "encrypted-backup",
            "packed-sql,remote-client", "packed-sql,encrypted-backup",
            "remote-client,encrypted-backup", "packed-sql,remote-client,encrypted-backup",
            "server", "server,packed-sql")


def snapshot(root):
    entries = Counter()
    declarations = 0
    for page in root.rglob("*.html"):
        if page.name in {"index.html", "all.html"}:
            continue
        source = page.read_text()
        if "<title>Redirection</title>" in source:
            continue
        path = str(page.relative_to(root))
        headers = HEADER.findall(source)
        if sum(kind == "rust item-decl" for _, kind, _ in headers) != 1:
            raise ValueError(f"expected one declaration on {page}")
        if source.count('class="code-header"') != len(headers) - 1:
            raise ValueError(f"unparsed header on {page}")
        declarations += 1
        owner = ""
        for _, kind, body in headers:
            text = " ".join(html.unescape(TAGS.sub("", body)).split())
            targets = tuple(html.unescape(x) for x in LINKS.findall(body))
            if not text:
                raise ValueError(f"empty signature on {page}")
            if text.startswith(("impl ", "impl<")):
                owner = text
            entries[(path, kind, owner, text, targets)] += 1
    if declarations < 250 or len(entries) < 3500:
        raise ValueError(f"unexpectedly small snapshot of {root}")
    digest = sha256()
    for item in sorted(entries.elements()):
        digest.update((repr(item) + "\n").encode())
    return entries, declarations, digest.hexdigest()


def main():
    changes = defaultdict(list)
    print("features pages_before pages_after entries_before entries_after sha256_before sha256_after")
    for features in FEATURES:
        old, n, before = snapshot(Path("v0.9.0") / features)
        new, m, after = snapshot(Path("HEAD") / features)
        print(features, n, m, old.total(), new.total(), before, after, flush=True)
        for sign, delta in (("-", old - new), ("+", new - old)):
            for item in delta.elements():
                changes[sign, item].append(features)
    for (sign, item), combinations in sorted(changes.items()):
        print(sign, item, combinations)


if __name__ == "__main__":
    main()
