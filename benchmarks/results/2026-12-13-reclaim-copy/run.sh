# Run in a fresh disposable directory containing executables A and B.
set -eu
for layout in ordered scattered inline; do
  mkdir "$layout"
  engine=economy
  if [ "$layout" = inline ]; then engine=economy-inline; fi
  stride=1
  if [ "$layout" = scattered ]; then stride=7919; fi
  STRIDE=$stride ./A "$engine" "$layout" 250000 prepare >&2
  if [ "$layout" != scattered ]; then
    ./A "$engine" "$layout" 250000 reclaim >&2
  fi
  ./A "$engine" "$layout" 250000 scan >&2
  mv "$layout/store" "$layout/saved"
  for arm in A B B A B A A B; do
    echo "$layout $arm"
    cp -a "$layout/saved" "$layout/store"
    "./$arm" "$engine" "$layout" 250000 reclaim
    "./$arm" "$engine" "$layout" 250000 scan
    rm -rf "$layout/store"
  done
done
