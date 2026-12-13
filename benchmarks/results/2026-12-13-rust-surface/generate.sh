set -eu
base=$PWD
for ref in HEAD v0.9.0; do
  cd "$base/$ref"
  export CARGO_TARGET_DIR="$base/$ref/target" CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0
  for features in '' packed-sql remote-client encrypted-backup \
      packed-sql,remote-client packed-sql,encrypted-backup \
      remote-client,encrypted-backup packed-sql,remote-client,encrypted-backup \
      server server,packed-sql
  do
    echo "$ref ${features:-none}"
    cargo +stable doc --offline --locked --lib --no-deps --no-default-features --features "$features"
    mv target/doc/database_engine "${features:-none}"
  done
done
