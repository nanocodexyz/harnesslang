#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "$#" -ne 0 ]; then
  echo 'usage: scripts/bootstrap-front.sh' >&2
  exit 2
fi
export SHIPPY_REMOTE_BUILD=0
export RUSTUP_TOOLCHAIN=1.99.0
hl="$PWD/target/release/hl"
host="$PWD/hosts/native/target/release/hl-host"
[ -x "$hl" ] && [ -x "$host" ]
rustfmt --edition 2024 --check scripts/bootstrap-front-oracle.rs scripts/bootstrap-front-parse.rs
mkdir -p output
work=$(mktemp -d "$PWD/output/bootstrap-front.XXXXXXXX")
echo "bootstrap front: retaining inputs, logs and results in $work"
rustc --edition=2024 -O scripts/bootstrap-front-oracle.rs -o "$work/oracle" 2> "$work/oracle-build.log"
rustc --edition=2024 -O scripts/bootstrap-front-parse.rs -o "$work/parse-oracle" 2> "$work/parse-build.log"
python3 -B scripts/bootstrap-front.py --hl "$hl" --host "$host" --oracle "$work/oracle" \
  --parse-oracle "$work/parse-oracle" --out "$work/results"
echo 'bootstrap front: lexer and Rust parser interchange checks passed; not a full compiler bootstrap'
