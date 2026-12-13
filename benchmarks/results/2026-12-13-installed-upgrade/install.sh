set -eu
package=emda-db-0.9.0-x86_64-unknown-linux-gnu
test ! -e /usr/local/bin/emda-server
(cd /lab && grep '  candidate.tar.gz$' pins | sha256sum -c -)
cd /tmp
tar -xzf /lab/candidate.tar.gz
(cd "$package" && sha256sum -c SHA256SUMS)
test "$("$package/bin/emda-server" --version)" = "emda-server 0.9.0"
install -m 0755 "$package/bin/emda-server" /usr/local/bin/emda-server
test "$(command -v emda-server)" = /usr/local/bin/emda-server
test "$(stat -c %a /usr/local/bin/emda-server)" = 755
cmp "$package/bin/emda-server" /usr/local/bin/emda-server
cd /lab
export EMDA_SERVER=/usr/local/bin/emda-server
