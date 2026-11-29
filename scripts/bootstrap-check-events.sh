#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "$#" -ne 0 ]; then
  echo 'usage: scripts/bootstrap-check-events.sh' >&2
  exit 2
fi
export SHIPPY_REMOTE_BUILD=0
export RUSTUP_TOOLCHAIN=1.99.0
export CARGO_NET_OFFLINE=true
hl="$PWD/target/release/hl"
host="$PWD/hosts/native/target/release/hl-host"
[ -x "$hl" ] && [ -x "$host" ]
mkdir -p output
work=$(mktemp -d "$PWD/output/bootstrap-check-events.XXXXXXXX")
echo "bootstrap ordered events prefix: retaining evidence in $work"
mkdir "$work/artifacts"
python3 -B scripts/bootstrap-check-events-build.py --out "$work/check.hl" --manifest "$work/composition.json"
python3 -B scripts/bootstrap-check-events-oracle.py --out "$work/oracle.rs" --manifest "$work/oracle.json" --oracle "$work/artifacts/prefix-oracle" --rustc "$(rustup which rustc)"
common=(--hl "$hl" --host "$host" --program "$work/check.hl" --composition "$work/composition.json" --oracle "$work/artifacts/prefix-oracle" --oracle-manifest "$work/oracle.json")
python3 -B scripts/bootstrap-check-events.py "${common[@]}" --fixture-contracts-only --out "$work/contracts"
python3 -B scripts/bootstrap-check-events.py "${common[@]}" --out "$work/tiny" --case events/empty --case events/wallet-minimal --case events/state-scalars --case events/event-all --case events/interrupt-all-order --case events/wallet-zero-charge --case events/guard-invalid-everything
python3 -B scripts/bootstrap-check-events.py "${common[@]}" --out "$work/results"
echo 'bootstrap ordered events prefix: any Spawn stops before spawns; spawn-free metadata through interrupts only; functions and later validation pending; never accepted IR/full checker/stage1'
