#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "$#" -ne 0 ]; then
  echo 'usage: scripts/bootstrap-check-globals.sh' >&2
  exit 2
fi
export SHIPPY_REMOTE_BUILD=0
export RUSTUP_TOOLCHAIN=1.99.0
export CARGO_NET_OFFLINE=true
hl="$PWD/target/release/hl"
host="$PWD/hosts/native/target/release/hl-host"
[ -x "$hl" ] && [ -x "$host" ]
mkdir -p output
work=$(mktemp -d "$PWD/output/bootstrap-check-globals.XXXXXXXX")
echo "bootstrap guarded globals: retaining evidence in $work"
python3 -B scripts/bootstrap-check-globals-build.py --out "$work/check.hl" --manifest "$work/composition.json"
python3 -B scripts/bootstrap-check-globals-oracle.py --out "$work/oracle.rs" --manifest "$work/oracle.json" --oracle "$work/oracle" --rustc "$(rustup which rustc)"
common=(--hl "$hl" --host "$host" --program "$work/check.hl" --composition "$work/composition.json" --oracle "$work/oracle" --oracle-manifest "$work/oracle.json")
python3 -B scripts/bootstrap-check-globals.py "${common[@]}" --fixture-contracts-only --out "$work/contracts"
python3 -B scripts/bootstrap-check-globals.py "${common[@]}" --out "$work/results"
echo 'bootstrap guarded globals: any Spawn stops before spawns; spawn-free metadata through listings only; not accepted IR/full checker/stage1'
