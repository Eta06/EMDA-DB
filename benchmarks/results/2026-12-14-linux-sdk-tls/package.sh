set -eu
read -r revision epoch <source
image=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
mkdir linux-release unpack
docker run --rm --pull=never --network none -v "$PWD:/work:ro" -v "$PWD/linux-release:/out" -w /work "$image" sh -ec '
  set -- --commit "$1" --source-date-epoch "$2" --tag v0.9.0 --cargo-metadata metadata.json
  python -B scripts/package_linux_release.py build "$@" --binary target/release/emda-server --output /out
  python -B scripts/package_linux_release.py verify "$@" --directory /out
' sh "$revision" "$epoch"
(cd linux-release && sha256sum -c SHA256SUMS && cat SHA256SUMS)
tar xzf linux-release/*.tar.gz -C unpack --strip-components=1
(cd unpack && sha256sum -c SHA256SUMS)
cmp target/release/emda-server unpack/bin/emda-server
sha256sum unpack/bin/emda-server target/release/examples/tls_identity_client node
