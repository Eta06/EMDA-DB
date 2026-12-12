"""Cross the server and driver revisions in a balanced order on loopback."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import secrets
import sys
import tempfile

import upgrade_drill as drill
from trial import measure, participant

# Each arm follows every other arm once per four complete rounds.
ORDER = ("ABDC", "BCAD", "CDBA", "DACB") * 2
ARMS = dict(A=(0, 0), B=(1, 0), C=(0, 1), D=(1, 1))


def main():
    _, old, new = sys.argv
    versions = [participant(old, "baseline"), participant(new, "candidate")]
    sdks = [hashlib.sha256((Path(p) / "sdk/python/emda_db.py").read_bytes()).hexdigest()
            for p in (old, new)]
    if sdks[0] == sdks[1] or versions[0][2] == versions[1][2]:
        raise ValueError("need distinct builds of both components")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        ca, key = drill.generate_self_signed_tls(root / "tls", [])
        token = {p: secrets.token_hex(32) for p in ("ordinary", "economy")}
        projects = [drill.build_project_spec("ordinary", token["ordinary"]),
                    drill.build_project_spec("economy", token["economy"], economy_bytes=16 << 20)]
        config = drill.write_server_config(root / "config.json",
            data_root=drill.make_private_dir(root / "data"), tls_cert=ca, tls_key=key, projects=projects)
        for pair, order in enumerate(ORDER):
            for arm in order:
                server, client = ARMS[arm]
                binary, _, sha = versions[server]
                with redirect_stdout(io.StringIO()) as output:
                    # Only 'old' in the first round initializes the fixture.
                    measure(config, ca, token, "old" if arm == "A" else arm,
                            (binary, versions[client][1], sha), pair)
                for row in map(json.loads, output.getvalue().splitlines()):
                    print(json.dumps(dict(row, label=arm, sdk=sdks[client])), flush=True)


if __name__ == "__main__":
    main()
