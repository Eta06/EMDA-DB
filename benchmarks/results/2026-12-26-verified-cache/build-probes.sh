#!/bin/sh
set -eu
export LC_ALL=C

die() { printf '%s\n' "$*" >&2; exit 1; }

# Use the same host rustc as the completed Cargo build. OUTPUT_DIR must be new.
[ "$#" -eq 2 ] && [ -n "$1" ] && [ -n "$2" ] || {
    printf 'Usage: %s TARGET_DIR OUTPUT_DIR\n' "$0" >&2
    exit 2
}
source_dir=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd -P)
release=$(CDPATH= cd -P -- "$1/release" && pwd -P) || die "Missing release directory under $1"
case "$2" in
    /*) output=$2 ;;
    *) output=$PWD/$2 ;;
esac

one_file() {
    kind=$1
    shift
    found=
    for file do
        [ -e "$file" ] || [ -L "$file" ] || continue
        [ -f "$file" ] && [ -r "$file" ] || die "Invalid $kind: $file"
        [ -z "$found" ] || die "Ambiguous $kind: $found and $file"
        found=$file
    done
    printf '%s\n' "$found"
}

deps_rlib=$(one_file rlib "$release"/deps/libdatabase_engine-*.rlib)
out_rlib=$(one_file rlib "$release"/build/database-engine/*/out/libdatabase_engine-*.rlib)
if [ -n "$deps_rlib" ] && [ -n "$out_rlib" ]; then
    [ "${deps_rlib##*/}" = "${out_rlib##*/}" ] &&
        { [ "$deps_rlib" -ef "$out_rlib" ] || cmp -s "$deps_rlib" "$out_rlib"; } ||
        die "Conflicting rlibs: $deps_rlib and $out_rlib"
fi
rlib=${out_rlib:-$deps_rlib}
[ -n "$rlib" ] || die "Missing database_engine rlib under $release"

example=$(one_file example "$release/examples/economy_index_bench")
out_example=$(one_file example "$release"/build/database-engine/*/out/economy_index_bench)
if [ -n "$example" ] && [ -n "$out_example" ]; then
    [ "$example" -ef "$out_example" ] || cmp -s "$example" "$out_example" ||
        die "Conflicting examples: $example and $out_example"
fi
bench=${example:-$out_example}
[ -n "$bench" ] && [ -x "$bench" ] || die "Missing executable economy_index_bench under $release"
for probe in hot_readers allocation; do
    [ -f "$source_dir/$probe.rs" ] && [ -r "$source_dir/$probe.rs" ] ||
        die "Missing probe source: $source_dir/$probe.rs"
done

if command -v sha256sum >/dev/null 2>&1; then
    sha256() { sha256sum; }
elif command -v shasum >/dev/null 2>&1; then
    sha256() { shasum -a 256; }
else
    die 'Install sha256sum or shasum'
fi

# Use stdin for hashing and record only artifact names in the provenance.
digest() {
    checksum=$(sha256 < "$1") || return 1
    printf '%s\n' "${checksum%% *}"
}
HOT_READERS_RLIB_SHA256=$(digest "$rlib")
HOT_READERS_RLIB=${rlib##*/}
export HOT_READERS_RLIB_SHA256 HOT_READERS_RLIB

set -- --edition 2024 -O --extern "database_engine=$rlib" --remap-path-prefix "$source_dir=."
if [ -n "$out_rlib" ]; then
    for dep in "$release"/build/*/*/out; do
        [ -d "$dep" ] || continue
        set -- "$@" -L "dependency=$dep"
    done
else
    set -- "$@" -L "dependency=$release/deps"
fi

mkdir "$output" || die "Cannot create output directory: $output"
cleanup() {
    rm -f -- "$output/bench" "$output/hot_readers" "$output/allocation" "$output/HOT_READERS_RLIB_SHA256"
    rmdir -- "$output"
}
trap cleanup 0
trap 'exit 1' HUP INT TERM

cp -p "$bench" "$output/bench"
for probe in hot_readers allocation; do
    "${RUSTC:-rustc}" "$@" "$source_dir/$probe.rs" -o "$output/$probe"
done
printf '%s\n' "$HOT_READERS_RLIB_SHA256" > "$output/HOT_READERS_RLIB_SHA256"

bench_sha=$(digest "$output/bench")
hot_sha=$(digest "$output/hot_readers")
alloc_sha=$(digest "$output/allocation")
printf '%s  %s\n' "$bench_sha" bench "$hot_sha" hot_readers "$alloc_sha" allocation \
    "$HOT_READERS_RLIB_SHA256" "$HOT_READERS_RLIB"
trap - 0 HUP INT TERM
