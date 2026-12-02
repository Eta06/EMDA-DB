set -eu
R=$(cd "$(dirname "$0")" && pwd); B=$R/target/release/examples/economy_index_bench; N=${1:-1000000}
cd $R; exec >> grow-$N.log 2>&1
echo "start $(date -Is) keys=$N bench=$(sha256sum $B | cut -c1-16) block=${EMDA_PROBE_CHECKPOINT_BLOCK_BYTES:-32768}"
drop() { sync; echo 3 | sudo -n tee /proc/sys/vm/drop_caches >/dev/null; }
rm -rf g; mkdir g; drop
taskset -c 0,1 $B checkpoint $R/g $N grow
drop; taskset -c 0,1 $B checkpoint $R/g $N verify-grown
drop; taskset -c 0,1 $B checkpoint $R/g $N read
du -sm g; ls -la g g/store | grep -v '^total'; rm -rf g; echo "done $(date -Is)"
