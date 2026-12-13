set -eu
for arm in A B B A B A A B; do
  echo "$arm"
  "./$arm" economy-inline data 250000 reclaim
  "./$arm" economy-inline data 250000 scan
done
