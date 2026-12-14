set -eu
file=node-v24.19.0-linux-x64.tar.xz
curl -fSsL --retry 2 --max-time 120 "https://nodejs.org/dist/v24.19.0/$file" -o "$file"
echo "14b342e71204f811bde6153be8e04b62aef63c236fef92b55f9c83154b409647  $file" | sha256sum -c -
tar -xJf "$file" --strip-components=2 node-v24.19.0-linux-x64/bin/node
sha256sum node
docker run --rm --network=none --pull=never -v "$PWD/node:/node:ro" python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d /node -p 'process.version+" "+process.versions.openssl'
