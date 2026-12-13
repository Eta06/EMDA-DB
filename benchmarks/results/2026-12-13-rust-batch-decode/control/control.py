"""Run from the repository root with a working Python 3.15 hybrid TLS SDK."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(Path("sdk/python").resolve()))
from test_conditional_kv import _ServerFixture, _TOKENS


mode, = sys.argv[1:]
if mode not in ("shared", "separate"):
    raise SystemExit("choose shared or separate")


def build(root):
    os.environ["CARGO_TARGET_DIR"] = str(root / "target")
    archive = root / "source.tar"
    subprocess.run(["git", "archive", "-o", archive, "cacf09a1", "src", "tests/fixtures",
                    "Cargo.toml", "Cargo.lock", "examples"], check=True)
    subprocess.run(["tar", "xf", archive, "-C", root], check=True)
    source = root / "src/remote.rs"
    current = source.read_text()
    old = subprocess.check_output(["git", "show", "a478e3ae:src/remote.rs"], text=True)
    begin = old.index("fn decode_many(")
    end = old.index("fn exchange(", begin)
    legacy = old[begin:end].replace("fn decode_many(", "pub fn legacy(")
    start = old.index("    pub fn kv_get_many(&mut self")
    stop = old.index("    fn send(", start)
    if mode == "shared":
        method = ("    #[inline(never)]\n" + old[start:stop].replace(
            "kv_get_many(&mut self,", "kv_control(&mut self, decode: fn(Value, usize) -> Result<Vec<Option<Vec<u8>>>, Error>,"
        ).replace("decode_many(", "decode("))
    else:
        method = old[start:stop].replace("kv_get_many", "kv_old").replace("decode_many(", "legacy(")
    source.write_text(current.replace("    fn send(", method + "    fn send(", 1)
                      .replace("fn decode_many(", legacy + "pub fn decode_many(", 1))
    original = (HERE.parent / "batch_decode.rs").read_text().replace(
        "fn main() {", 'fn main() {\n    if std::env::args().nth(1).as_deref() == Some("local") { return local(); }'
    )
    prefix = original[:original.index("    for (size, count, calls)")]
    (root / "examples/control.rs").write_text(prefix + (HERE / f"{mode}.rs.in").read_text())
    subprocess.run(["cargo", "build", "--locked", "--offline", "--release", "--features",
                    "server,packed-sql", "--example", "control", "--bin", "emda-server"],
                   check=True, cwd=root)
    return Path(os.environ.get("CARGO_TARGET_DIR", root / "target")).resolve() / "release"


with tempfile.TemporaryDirectory() as tmp:
    release = build(Path(tmp))
    probe = release / "examples/control"
    subprocess.run([probe, "local"], check=True)
    os.environ["EMDA_SERVER"] = str(release / "emda-server")
    with _ServerFixture() as fx:
        for profile in ("ordinary", "economy"):
            fx.client(profile, "writer").kv_put("k/64/0", bytes(range(64)))
            for trial in range(12):
                inputs = dict(port=fx.port, project=profile, ca=str(fx.cert),
                              token=_TOKENS[profile, "reader"])
                subprocess.run([probe, str(trial)], input=json.dumps(inputs), check=True,
                               text=True, timeout=30)
