set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
echo 'fa9b728bb9b28f228c15f32c3913d9132743b86c696f7c0e4b5b0118819f6498  emda-server' | sha256sum -c -
set -- $(find target/release/build -name 'libaws_lc_0_47_0_crypto.a')
test "$#" = 1
docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m \
  -v "$PWD:/lab" -w /lab "$rust" cc -O2 -Wall -Wextra -Werror provider.c "$1" \
  -Wl,--wrap=aws_lc_0_47_0_jent_entropy_collector_alloc -Wl,--wrap=aws_lc_0_47_0_jent_read_entropy \
  -pthread -ldl -lm -o provider
sha256sum "$1" provider emda-server probe src/bin/emda_server/main.rs Cargo.lock > binaries
run() {
  docker run --rm --pull=never --network none --cpus=2 --memory=256m --memory-swap=256m \
    -v "$PWD:/lab:ro" -w /lab "$py" "$@"
}
run sh -ec 'echo first_ns,alloc_ns,read_ns,allocs,reads; for i in $(seq 16); do ./provider; done' > library.csv
run python -B -W error session.py > sessions.jsonl
sha256sum library.csv sessions.jsonl binaries > SHA256SUMS
