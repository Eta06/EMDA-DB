#!/bin/sh
set -u
B=/lab/bench; E=$1; N=$2; D=/lab/fx-$E-$N; cg=/sys/fs/cgroup
snap() { echo "cgroup after=$1 peak_mib=$(( $(cat $cg/memory.peak) / 1048576 )) current_mib=$(( $(cat $cg/memory.current) / 1048576 )) $(grep -E "^(anon|file) " $cg/memory.stat | awk "{printf \"%s_mib=%d \", \$1, \$2/1048576}") $(tr "\n" " " < $cg/memory.events)"; }
echo "start $(date -Is) engine=$E keys=$N memory.max=$(cat $cg/memory.max) bench=$(sha256sum $B | cut -c1-16)"
rm -rf $D; mkdir -p $D; snap start
for p in prepare read write-same write-distinct verify read; do $B $E $D $N $p; echo "exit=$?"; snap $p; done
du -sm $D; rm -rf $D; echo "done $(date -Is)"
