set -eu
R=$(cd "$(dirname "$0")" && pwd); B=$R/target/release/examples/economy_index_bench; N=${1:-4000000}
cd $R; exec >> results-$N.log 2>&1
echo "start $(date -Is) keys=$N host=$(uname -r) cpu=$(tr -d '\0' </proc/device-tree/model) fs=$(findmnt -T $R -rno SOURCE,FSTYPE)"
sha256sum $B; grep -h '^version' /home/emir/emda-kv-goal.03OYEc/vendor/libsqlite3-sys/Cargo.toml
drop() { sync; echo 3 | sudo -n tee /proc/sys/vm/drop_caches >/dev/null; }
for e in store checkpoint sqlite; do
  d=$R/fx-$e-$N; rm -rf $d; mkdir -p $d
  taskset -c 0,1 $B $e $d $N prepare
  drop; taskset -c 0,1 $B $e $d $N read
  taskset -c 0,1 $B $e $d $N write-same
  taskset -c 0,1 $B $e $d $N write-distinct
  drop; taskset -c 0,1 $B $e $d $N verify
  drop; taskset -c 0,1 $B $e $d $N read
  echo "disk engine=$e $(du -sm $d | cut -f1)MiB"; ls -la $d $d/store 2>/dev/null | grep -v '^total'
done
echo "done $(date -Is)"
