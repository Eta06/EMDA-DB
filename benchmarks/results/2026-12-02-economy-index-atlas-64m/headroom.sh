#!/bin/sh
set -eu
B=/lab/bench; N=$1; D=/lab/hr-$N; cg=/sys/fs/cgroup
snap() { echo "cgroup after=$1 peak_mib=$(( $(cat $cg/memory.peak) / 1048576 )) $(grep -E "^(anon|file) " $cg/memory.stat | awk "{printf \"%s_mib=%d \", \$1, \$2/1048576}") $(grep -E "^(max|oom_kill) " $cg/memory.events | tr "\n" " ")"; }
echo "start $(date -Is) keys=$N fold_at=${EMDA_PROBE_FOLD_AT:-default} memory.max=$(cat $cg/memory.max) bench=$(sha256sum $B | cut -c1-16) label=diagnostic-not-acceptance"
rm -rf $D; mkdir -p $D
$B delta $D $N grow-worker; snap grow
$B delta $D $N verify-grown | grep -E "phase=verify|open_timings"
$B delta $D $N churn-worker; snap churn
$B delta $D $N verify-churn | grep -E "phase=verify|open_timings"
rm -rf $D; echo "done $(date -Is)"
