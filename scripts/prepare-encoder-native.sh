#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
out=${1:-output/encoder-native}
source=${2:-compiler/encode.hl}
options=()
if [ "$#" -gt 3 ]; then
  echo 'usage: prepare-encoder-native.sh [output-dir] [encoder.hl] [--borrow-reads]' >&2
  exit 1
fi
if [ "$#" -eq 3 ]; then
  [ "$3" = --borrow-reads ] || { echo 'expected --borrow-reads' >&2; exit 1; }
  options+=("$3")
fi
mkdir -p "$out"
export RUSTUP_TOOLCHAIN=${RUSTUP_TOOLCHAIN:-1.99.0}
export CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-$PWD/compiler/bench/target}
export CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-2}
export SHIPPY_REMOTE_BUILD=0
cargo build --release --locked --offline --manifest-path compiler/pure-bench/Cargo.toml
"$CARGO_TARGET_DIR/release/encoder-aot" "$source" "$out/encoder.rs" "${options[@]}"
rustc --edition=2024 -C opt-level=3 -C debuginfo=1 -A warnings "$out/encoder.rs" -o "$out/encoder-native"
python3 -B scripts/encoder-prepare-manifest.py "$out" "$source" "$CARGO_TARGET_DIR" "${options[@]}"
printf '%s\n' "$out/encoder-native"
