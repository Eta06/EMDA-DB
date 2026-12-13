"""Four-way economy follow-up using the original timed loop."""
import hashlib
import json
from pathlib import Path
import platform
import ssl
import sys
import tempfile

from repeat import drill, load, trial

# Each arm follows every other arm once per four rows.
ORDER = ("ACBD", "CDAB", "DBCA", "BADC")
SERVER = dict(A="A", B="B", C="A", D="B")
SDK = dict(A="A", B="B", C="B", D="A")


def main():
    binaries = dict(zip("AB", (Path(p).resolve(strict=True) for p in sys.argv[1:]), strict=True))
    sdks = {"A": load("A", Path("old")), "B": load("B", Path.cwd())}
    rows = [(f"k{i:07}", hashlib.shake_256(i.to_bytes(8, "big")).digest(4096))
            for i in range(16384)]
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        drill.generate_self_signed_tls(base / "tls", [])
        for pair, order in enumerate(ORDER * 2):
            for arm in order:
                with tempfile.TemporaryDirectory(dir=base) as folder:
                    data = trial(binaries[SERVER[arm]], sdks[SDK[arm]], "economy", rows, 16,
                                 base / "tls/cert.pem", Path(folder))
                results.append(dict(pair=pair, arm=arm, server=SERVER[arm], sdk=SDK[arm], **data))
                print(pair, arm, data["keys_s"], file=sys.stderr)
    print(json.dumps(dict(servers={arm: hashlib.sha256(p.read_bytes()).hexdigest()
                                   for arm, p in binaries.items()},
                          sdk_sha256={arm: hashlib.sha256(Path(sdk.__file__).read_bytes()).hexdigest()
                                      for arm, sdk in sdks.items()},
                          python=platform.python_version(), tls=ssl.OPENSSL_VERSION, results=results), indent=2))


if __name__ == "__main__":
    main()
