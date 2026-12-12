#!/bin/sh
# Usage, from the repository root:
#   sh benchmarks/results/2026-12-12-economy-documents-recheck/timing/run.sh SSH_HOST
# Builds only `git archive` of $REV in private lab directories on the Docker
# host, runs the original repro.py unchanged and then sweep.py, and removes the
# labs and their containers. Images are left as they were.
set -eu
HOST=$1
REV=48b1cf2c
OUT=benchmarks/results/2026-12-12-economy-documents-recheck/timing
ORIGINAL=benchmarks/results/2026-12-12-economy-documents-final/repro.py

remote() { ssh -o BatchMode=yes "$HOST" "$@"; }

LAB=$(remote 'umask 077; mktemp -d /var/tmp/emda-timing.XXXXXXXX')
SWEEP=$(remote 'umask 077; mktemp -d /var/tmp/emda-sweep.XXXXXXXX')
valid_lab() {
    tail=${1#"/var/tmp/$2."}
    case "$tail" in *[!a-zA-Z0-9]*) return 1 ;; esac
    test "${#tail}" -eq 8
}
valid_lab "$LAB" emda-timing && valid_lab "$SWEEP" emda-sweep || exit 1

L=$(basename "$LAB" | tr . -)
S=$(basename "$SWEEP" | tr . -)

cleanup() {
    remote "for p in $L $S; do docker ps -aq --filter name=^\$p- | xargs -r docker rm -f >/dev/null; done
        rm -rf -- $LAB $SWEEP
        echo containers_left=\$(docker ps -aq --filter name=^$L- --filter name=^$S- | wc -l)
        for d in $LAB $SWEEP; do test -e \$d && echo present \$d || echo removed \$d; done" |
        tee "$OUT/cleanup.log"
}
trap cleanup EXIT

remote "mkdir $LAB/src-copy"
git archive --format=tar $REV -- Cargo.toml Cargo.lock src examples tests sdk/python |
    remote "tar -xf - -C $LAB/src-copy --no-same-owner"
git show $REV:scripts/benchmarks/economy_documents_acceptance.py | remote "cat > $LAB/harness.py"
remote "cat > $LAB/repro.py" < $ORIGINAL
remote "cat > $SWEEP/sweep.py" < $OUT/sweep.py
remote "cd $LAB && find src-copy harness.py repro.py -type f -print0 | sort -z | xargs -0 sha256sum" \
    > "$OUT/source.sha256"

echo "building"
remote "timeout -s INT 480 docker run --rm --name $L-build --cpus=4 --memory=6g --memory-swap=6g \
    -v $LAB:/lab -w /lab/src-copy -e CARGO_HOME=/lab/cargo -e CARGO_TARGET_DIR=/lab/target \
    rust:1-bookworm sh -c 'rustc -V && cargo build --release --locked --features server \
    --bin emda-server 2>&1 | tail -5'" > "$OUT/build.log"
remote "cp $LAB/target/release/emda-server $LAB/emda-server && chmod 700 $LAB/emda-server &&
    cp $LAB/emda-server $LAB/harness.py $SWEEP/ && mkdir -p $SWEEP/src-copy/sdk &&
    cp -r $LAB/src-copy/sdk/python $SWEEP/src-copy/sdk/"

echo "original repro.py"
remote "timeout -s INT 420 python3 -B $LAB/repro.py" | sed -n 's/^REPORT //p' > "$OUT/repro-report.json"

echo "sweep"
remote "timeout -s INT 520 python3 -B $SWEEP/sweep.py" | sed -n 's/^REPORT //p' > "$OUT/sweep-report.json"
