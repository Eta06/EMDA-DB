# Only run inside a disposable source export.
set -eu
p=src/bin/emda_server/protocol.rs
test ! -e src/bin/emda_server/protocol/old.rs
cp base.rs src/bin/emda_server/protocol/base.rs
{
    echo '#[allow(dead_code)] #[path="base.rs"] mod wire_hex;'
    sed -n '/^pub(super) fn decode_put(/,/^}/p' "$p"
} >src/bin/emda_server/protocol/old.rs
{
    echo '#[cfg(test)] mod old;'
    cat bench.rs
} >> "$p"
