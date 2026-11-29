#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "$#" -ne 0 ]; then
  echo 'usage: scripts/bootstrap-check-tools.sh' >&2
  exit 2
fi
export SHIPPY_REMOTE_BUILD=0
export RUSTUP_TOOLCHAIN=1.99.0
export CARGO_NET_OFFLINE=true
hl="$PWD/target/release/hl"
host="$PWD/hosts/native/target/release/hl-host"
[ -x "$hl" ] && [ -x "$host" ]
mkdir -p output
work=$(mktemp -d "$PWD/output/bootstrap-check-tools.XXXXXXXX")
echo "bootstrap tools prefix: retaining all evidence in $work"
python3 -B scripts/bootstrap-check-tools-build.py --out "$work/check.hl" --manifest "$work/composition.json"
python3 -B scripts/bootstrap-check-tools-oracle.py --out "$work/oracle.rs" --manifest "$work/oracle.json" --oracle "$work/oracle" --rustc "$(rustup which rustc)"
python3 -B scripts/bootstrap-check-tools-boundary.py --oracle "$work/oracle" --oracle-manifest "$work/oracle.json" --program "$work/check.hl" --composition "$work/composition.json" --out "$work/oracle-boundary"
python3 -B scripts/bootstrap-check-tools.py --hl "$hl" --host "$host" --program "$work/check.hl" --composition "$work/composition.json" --oracle "$work/oracle" --oracle-manifest "$work/oracle.json" --out "$work/results"
echo 'bootstrap tools: complete metadata through tools only; STOP before spawns; every Tool remains frontier; not accepted IR, full checker or bootstrap equivalence'
