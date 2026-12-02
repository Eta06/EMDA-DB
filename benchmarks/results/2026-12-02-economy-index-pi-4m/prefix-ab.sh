set -eu
R=$(cd "$(dirname "$0")" && pwd); B=$R/target/release/examples/economy_index_bench; N=1000000
cd $R; exec >> prefix-ab.log 2>&1
echo "start $(date -Is) bench=$(sha256sum $B | cut -c1-16) cpu=$(tr -d '\0' </proc/device-tree/model) fs=$(findmnt -T $R -rno SOURCE,FSTYPE) label=diagnostic-not-64MiB-acceptance no-drop-caches"
for rep in 1 2 3; do
  for every in none 1000; do
    if [ $((rep % 2)) = 1 ]; then order='baseline cached'; else order='cached baseline'; fi
    for variant in $order; do
      echo "=== rep=$rep every=$every variant=$variant load=$(cut -d' ' -f1-3 /proc/loadavg) top=$(ps -eo pcpu,comm --sort=-pcpu | sed -n 2,4p | tr -s ' ' | tr '\n' ';')"
      d=$R/ab-$rep-$every-$variant; rm -rf $d; mkdir -p $d
      env $( [ $every != none ] && echo EMDA_BENCH_PUBLISH_EVERY=$every ) $( [ $variant = cached ] && echo EMDA_PROBE_FOLD_CACHED_PREFIX=1 ) taskset -c 0,1 $B delta $d $N grow-worker
      taskset -c 0,1 $B delta $d $N verify-grown | grep -E 'phase=verify|open_timings'
      rm -rf $d
    done
  done
done
echo "done $(date -Is)"
