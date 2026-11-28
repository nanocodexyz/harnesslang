#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

mkdir -p output
scratch=$(mktemp -d "$PWD/output/check-config.XXXXXXXX")
trap 'rm -rf "$scratch"' EXIT

cargo() {
  echo 'check-config: build reached during configuration-only invocation' >&2
  return 73
}
export -f cargo

for jobs in 1 2 "$(nproc)"; do
  CHECK_JOBS="$jobs" scripts/check.sh --check-config > "$scratch/stdout" 2> "$scratch/stderr"
  grep -qxF "check.sh: configuration ok (CHECK_JOBS=$jobs)" "$scratch/stdout"
  [ ! -s "$scratch/stderr" ]
done
env -u CHECK_JOBS bash scripts/check.sh --check-config > "$scratch/unset-stdout" 2> "$scratch/unset-stderr"
grep -qxF "check.sh: configuration ok (CHECK_JOBS=$(nproc))" "$scratch/unset-stdout"
[ ! -s "$scratch/unset-stderr" ]
CHECK_JOBS= scripts/check.sh --check-config > "$scratch/stdout" 2> "$scratch/stderr"
grep -qxF "check.sh: configuration ok (CHECK_JOBS=$(nproc))" "$scratch/stdout"
[ ! -s "$scratch/stderr" ]

for jobs in 0 00 01 -1 +1 1.0 '1+1' ' 1' abc 999999999999999999999999999999999999; do
  status=0
  CHECK_JOBS="$jobs" scripts/check.sh --check-config > "$scratch/stdout" 2> "$scratch/stderr" || status=$?
  [ "$status" -eq 2 ]
  [ ! -s "$scratch/stdout" ]
  grep -qxF 'check.sh: CHECK_JOBS must be a positive decimal integer representable by Bash' "$scratch/stderr"
done

for argument in --unknown '--check-config extra'; do
  read -ra arguments <<< "$argument"
  status=0
  CHECK_JOBS=1 scripts/check.sh "${arguments[@]}" > "$scratch/stdout" 2> "$scratch/stderr" || status=$?
  [ "$status" -eq 2 ]
  [ ! -s "$scratch/stdout" ]
  grep -qxF 'usage: scripts/check.sh [--check-config]' "$scratch/stderr"
done
echo 'check-config: valid parallelism accepted; invalid parallelism and arguments rejected before builds'
