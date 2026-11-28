#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "$#" -ne 0 ]; then
  echo 'usage: scripts/bootstrap-check.sh' >&2
  exit 2
fi
export SHIPPY_REMOTE_BUILD=0
export RUSTUP_TOOLCHAIN=1.99.0
hl="$PWD/target/release/hl"
host="$PWD/hosts/native/target/release/hl-host"
[ -x "$hl" ] && [ -x "$host" ]
mkdir -p output
work=$(mktemp -d "$PWD/output/bootstrap-check.XXXXXXXX")
echo "bootstrap check: retaining all evidence in $work"
python3 -B scripts/bootstrap-check-build.py --out "$work/check.hl" --manifest "$work/composition.json"
python3 -B scripts/bootstrap-check-oracle.py --out "$work/oracle.rs" --manifest "$work/oracle.json" --oracle "$work/oracle" --rustc "$(rustup which rustc)"
python3 -B scripts/bootstrap-check.py --hl "$hl" --host "$host" --program "$work/check.hl" --composition "$work/composition.json" --oracle "$work/oracle" --oracle-manifest "$work/oracle.json" --out "$work/results"
echo 'bootstrap check: model-free Const/Type foundation only; unsupported declarations are not semantic passes; not a full checker or compiler bootstrap'
