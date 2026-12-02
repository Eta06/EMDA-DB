#!/bin/sh
# Runs inside the 64 MiB container; every phase shares this cgroup.
set -eu
B=/lab/bench; N=$1; D=/lab/fx-$N; cg=/sys/fs/cgroup
snap() { echo "cgroup after=$1 peak_mib=$(( $(cat $cg/memory.peak) / 1048576 )) current_mib=$(( $(cat $cg/memory.current) / 1048576 )) $(grep -E "^(anon|file) " $cg/memory.stat | awk "{printf \"%s_mib=%d \", \$1, \$2/1048576}") $(tr "\n" " " < $cg/memory.events)"; }
echo "start $(date -Is) keys=$N memory.max=$(cat $cg/memory.max) swap.max=$(cat $cg/memory.swap.max) bench=$(sha256sum $B | cut -c1-16) block=${EMDA_PROBE_CHECKPOINT_BLOCK_BYTES:-32768}"
rm -rf $D; mkdir -p $D; snap start
for p in grow verify-grown read; do $B checkpoint $D $N $p; snap $p; done
for p in write-same write-distinct verify read; do $B checkpoint $D $N $p; snap $p; done
du -sm $D; rm -rf $D; echo "done $(date -Is)"
