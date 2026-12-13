set -eu
for prefix in 25000 250000 0; do
  mkdir "$prefix"
  SCATTER=$prefix ./A economy "$prefix" 250000 prepare
  ./A economy "$prefix" 250000 scan
  mv "$prefix/store" "$prefix/saved"
  for arm in A B B A B A A B; do
    echo "prefix=$prefix arm=$arm"
    cp -a "$prefix/saved" "$prefix/store"
    "./$arm" economy "$prefix" 250000 reclaim
    "./$arm" economy "$prefix" 250000 scan
    rm -rf "$prefix/store"
  done
done
