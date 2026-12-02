set -eu
R=$(cd "$(dirname "$0")" && pwd); B=$R/target/release/examples/economy_index_bench; N=4000000
cd $R; exec >> ab-$N.log 2>&1
echo "start $(date -Is) keys=$N cpu=$(tr -d '\0' </proc/device-tree/model) fs=$(findmnt -T $R -rno SOURCE,FSTYPE) bench=$(sha256sum $B | cut -c1-16)"
drop() { sync; echo 3 | sudo -n tee /proc/sys/vm/drop_caches >/dev/null; }
rm -rf base; mkdir base; taskset -c 0,1 $B checkpoint $R/base $N prepare
for S in 32768 8192 4096; do
  rm -rf fx; cp -a base fx; export EMDA_PROBE_CHECKPOINT_BLOCK_BYTES=$S
  for p in read scan write-same write-distinct verify read; do drop; taskset -c 0,1 $B checkpoint $R/fx $N $p | sed "s/^/S=$S /"; done
  rm -rf fx
done
rm -rf base; echo "done $(date -Is)"
