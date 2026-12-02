#!/bin/sh
# Diagnostic delta vs full-rollover maintenance A/B on a preseeded base,
# inside the 64 MiB container; every phase of one repetition shares it.
set -eu
B=/lab/bench; K=$1; N=$2; R=$3; D=/lab/maint-$K-$R; cg=/sys/fs/cgroup
snap() { echo "cgroup kind=$K rep=$R after=$1 peak_mib=$(( $(cat $cg/memory.peak) / 1048576 )) $(grep -E "^(anon|file) " $cg/memory.stat | awk "{printf \"%s_mib=%d \", \$1, \$2/1048576}") $(grep -E "^(max|oom_kill) " $cg/memory.events | tr "\n" " ")"; }
rm -rf $D; cp -a /lab/maint-base $D
for p in maint verify-maint read; do $B $K $D $N $p | sed "s/^/kind=$K rep=$R /"; snap $p; done
ls $D/store | grep -c emda-run | sed "s/^/kind=$K rep=$R delta_files=/"; du -sm $D | sed "s/^/kind=$K rep=$R /"; rm -rf $D
