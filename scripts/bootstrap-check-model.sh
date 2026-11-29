#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "$#" -ne 0 ]; then
  echo 'usage: scripts/bootstrap-check-model.sh' >&2
  exit 2
fi
export SHIPPY_REMOTE_BUILD=0
export RUSTUP_TOOLCHAIN=1.99.0
hl="$PWD/target/release/hl"
host="$PWD/hosts/native/target/release/hl-host"
[ -x "$hl" ] && [ -x "$host" ]
mkdir -p output
work=$(mktemp -d "$PWD/output/bootstrap-check-model.XXXXXXXX")
echo "bootstrap model prefix: retaining all evidence in $work"
python3 -B scripts/bootstrap-check-model-build.py --out "$work/check.hl" --manifest "$work/composition.json"
python3 -B scripts/bootstrap-check-model-oracle.py --out "$work/oracle.rs" --manifest "$work/oracle.json" --oracle "$work/oracle" --rustc "$(rustup which rustc)"
python3 -B scripts/bootstrap-check-model.py --hl "$hl" --host "$host" --program "$work/check.hl" --composition "$work/composition.json" --oracle "$work/oracle" --oracle-manifest "$work/oracle.json" --out "$work/results"
echo 'bootstrap model: ordered prefix through settings only; prefix is NOT accepted IR; Climb unsupported; not a full checker or compiler bootstrap'
