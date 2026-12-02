#!/bin/sh
set -eu
B=/lab/bench; N=$1; D=/lab/gd-$N; cg=/sys/fs/cgroup
snap() { echo "cgroup after=$1 peak_mib=$(( $(cat $cg/memory.peak) / 1048576 )) current_mib=$(( $(cat $cg/memory.current) / 1048576 )) $(grep -E "^(anon|file) " $cg/memory.stat | awk "{printf \"%s_mib=%d \", \$1, \$2/1048576}") $(grep -E "^(max|oom_kill) " $cg/memory.events | tr "\n" " ")"; }
echo "start $(date -Is) keys=$N memory.max=$(cat $cg/memory.max) swap.max=$(cat $cg/memory.swap.max) bench=$(sha256sum $B | cut -c1-16) label=diagnostic-not-acceptance"
rm -rf $D; mkdir -p $D; snap start
$B delta $D $N grow-worker; snap grow-worker
$B delta $D $N verify-grown; snap verify-grown
$B delta $D $N read; snap read
du -sm $D; ls $D/store | head -20; rm -rf $D; echo "done $(date -Is)"
