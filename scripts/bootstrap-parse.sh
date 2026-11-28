#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "$#" -ne 0 ]; then
  echo 'usage: scripts/bootstrap-parse.sh' >&2
  exit 2
fi
export SHIPPY_REMOTE_BUILD=0
export RUSTUP_TOOLCHAIN=1.99.0
hl="$PWD/target/release/hl"
host="$PWD/hosts/native/target/release/hl-host"
[ -x "$hl" ] && [ -x "$host" ]
rustfmt --edition 2024 --check scripts/bootstrap-parse-oracle.rs
mkdir -p output
work=$(mktemp -d "$PWD/output/bootstrap-parse.XXXXXXXX")
echo "bootstrap parse: retaining inputs, logs and results in $work"
rustc --edition=2024 -O scripts/bootstrap-parse-oracle.rs -o "$work/oracle" 2> "$work/oracle-build.log"
python3 -B scripts/bootstrap-parse.py --hl "$hl" --host "$host" --oracle "$work/oracle" --out "$work/results"
echo 'bootstrap parse: expression and type arenas match Rust; not a whole-program parser or compiler bootstrap'
