#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "$#" -ne 0 ]; then
  echo 'usage: scripts/bootstrap-program.sh' >&2
  exit 2
fi
export SHIPPY_REMOTE_BUILD=0
export RUSTUP_TOOLCHAIN=1.99.0
hl="$PWD/target/release/hl"
host="$PWD/hosts/native/target/release/hl-host"
[ -x "$hl" ] && [ -x "$host" ]
rustfmt --edition 2024 --check scripts/bootstrap-program-oracle.rs
mkdir -p output
work=$(mktemp -d "$PWD/output/bootstrap-program.XXXXXXXX")
echo "bootstrap program: retaining inputs, logs and results in $work"
python3 -B scripts/bootstrap-program-build.py --out "$work/program.hl" --manifest "$work/composition.json" --oracle "$work/oracle"
python3 -B scripts/bootstrap-program.py --hl "$hl" --host "$host" --oracle "$work/oracle" --program "$work/program.hl" --composition "$work/composition.json" --out "$work/results"
python3 -B scripts/bootstrap-program.py --hl "$hl" --host "$host" --oracle "$work/oracle" --program "$work/program.hl" --composition "$work/composition.json" --resource --out "$work/resources"
echo 'bootstrap program: tracked sources match Rust AST events; not a compiler bootstrap or composed-parser self-parse'
echo 'bootstrap program: finite resource fixtures checked; not a complete source-size admission proof'
