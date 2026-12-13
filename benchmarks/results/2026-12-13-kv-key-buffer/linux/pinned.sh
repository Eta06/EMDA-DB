set -eu
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
mkdir pinned
docker run --rm --pull=never --network none --cpus=2 --cpuset-cpus=2,3 --memory=512m --memory-swap=512m -v "$PWD:/work:ro" -v "$PWD/pinned:/out" -w /work "$py" sh -ec '
for app in before after client; do
  cpu=2
  if [ "$app" = client ]; then cpu=3; fi
  cat > "/tmp/$app" <<EOF
#!/usr/local/bin/python
import os, sys
os.sched_setaffinity(0, {$cpu})
assert os.sched_getaffinity(0) == {$cpu}
os.execv("/work/$app", ["/work/$app", *sys.argv[1:]])
EOF
  chmod 700 "/tmp/$app"
done
for i in 1 2 3 4 5 6; do
  python -B benchmarks/results/2026-12-13-batch-frame/run.py /tmp/before /tmp/after /tmp/client > "/out/$i.txt"
  python -B benchmarks/results/2026-12-13-batch-frame/analyze.py "/out/$i.txt" > "/out/$i.summary"
done'
sha256sum before after client pinned/*.txt
