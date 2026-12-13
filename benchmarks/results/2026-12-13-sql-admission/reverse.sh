set -eu
export TMPDIR="$PWD/scratch"
test ! -e reverse.json
cd candidate
python3 -B - <<'PY' > ../reverse.json
from scripts.benchmarks import economy_sql_linux as bench
import sys

original = bench.lab.docker
def pinned(*args, **kwargs):
    if args[0] == "run":
        if "--network=none" in args and "-d" in args:
            args = ("run", "--cpuset-cpus=4,5", *args[1:])
        elif "-e" in args and "BENCH_TOKEN" in args:
            args = ("run", "--cpuset-cpus=6", *args[1:])
    return original(*args, **kwargs)

bench.lab.docker = pinned
sys.argv = ["economy_sql_linux", "../candidate-server", "../baseline-server", "--cycles", "12"]
bench.main()
PY
cd ..
sha256sum reverse.json
