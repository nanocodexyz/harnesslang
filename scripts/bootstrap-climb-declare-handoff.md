# Climb declaration prepass source handoff

Source-ready only, 2026-11-28 HST. No Rust or HL compiler, oracle binary, interpreter, native host, replay, timing, model or paid request executed. No semantic qualification or mutant kills are established.

## Boundary and composition

Base: `0ea6ed9d3736c9289c182cb9e26990d5f6ddfab6`. Publication branch: `lane/climb-declare-source`; the commit carrying this file is the source handoff, not a master change.

The new candidate accepts source text and runs existing HL lexer -> existing whole-program `pg_parse` -> ordered reserved/duplicate/Climb traversal -> declaration text -> the same lexer/parser -> real merged token pool and AST event merge. No duplicate parser, fabricated candidate AST, Rust candidate fallback or independent tuple comparator is used.

Only the `check::climb::declare(source) -> Checked<Option<ast::Program>>` prepass is represented. The canonical checker still explicitly rejects unexpanded Climb. Full expansion/lowering needs checked Globals and remains unimplemented. The real Claude/Codex/MPP paths, hosts, dependencies, canonical front/check sources, root documents and ratchets are unchanged.

### Ownership

- `declare-common.hl`, `declare-transport.hl`, `declare-entry.hl`: shared schema, token/name/position transport and connected entry.
- `declare-traverse.hl`: reserved checks, duplicate diagnostics and source-order traversal, independently implemented.
- `declare-generate.hl`, `declare-merge.hl`: exact declaration catalog and first-State merge, independently implemented.
- `bootstrap-climb-declare-oracle.py/.rs`, `bootstrap-climb-declare-fixtures.py`: actual unchanged Rust extraction and permanent fixture/mutation specifications, independently implemented.
- `bootstrap-climb-declare-build.py`, `bootstrap-climb-declare-compare.py`, `bootstrap-climb-declare-audit.py`: source composition, data-only comparison of real outputs and consumed-byte evidence.

## Transport contract

`none` is literal, after reserved-name validation. `some TOKENS_HEX EVENTS_HEX` exposes the actual merged token pool and complete Program event stream. Diagnostics preserve positions/order; only Rust lexical diagnostic messages are translated to the existing HL lexer category protocol by the data-only comparator.

The pool contains every original token including End, followed by every generated token including End. It is deliberately not a canonical parser input and is never reparsed. Existing indexed name readers can address both segments through offsets; future checker integration must explicitly consume this returned pool with the events, not reuse old tokens.

Generated tokens retain kind/payload but all receive first collected Climb.at. Generated name indexes canonicalize by kind, position and payload; generated positional references select the original first-Climb token. Embedded TypeArena nodes preserve kind/child/root/count, rewrite line/column/head position, and resolve named types/capacities to real merged byte offsets. Constant scalar values and original expression arenas are untouched.

The actual Rust oracle extracts `prefix`, `collect_block`, `collect`, `climbs`, `declarations`, `reserved`, `declare`, eight constants and actual Checked/error/quoted definitions byte-for-byte. It reuses the existing full AST projector with nine explicit transport adapter groups, not a second semantic implementation. Twenty exact extraction spans, offsets and hashes are retained in `bootstrap-climb-declare-source.json`.

The old projector's position-only lookup could not distinguish generated names. The new oracle requires Name-kind matches for type/capacity references; capacities `kept`, `running`, `failed`, `u64`, `cycle`, `_climb_one` have permanent prediction fixtures. Generic Name events are unambiguous for this exact generated catalog: prefixed identifiers cannot collide with enum text, enum text precedes any capacity Name, and original positions are unique. The existing synthetic session-end case remains intact. Arbitrary Inlined AST input is outside the parser-reachable boundary.

## Invariants and bounds

Reserved validation precedes no-change and duplicates. Collection is preorder, traversing propose then measure, source items/blocks/arms in order. The first duplicate reports its second name position and previous name position. Generated non-State items precede originals; original Program name and original item order survive. Hidden fields append only to the first State; later States are unchanged; absent State becomes a new final item at first Climb.at. Cost/failures/wall/RuleBest/end/candidates and metric fields follow the Rust catalog exactly.

Full caller profile B=131072 retains the existing source admission; tiny B=4096 is an explicit finite qualification caller policy. Original source and generated declaration text each have a separate B-byte admission check. Composed parser capacity P=2B+1 derives from two admitted streams plus one extra retained End record. Token count <=2B+2, token bytes <=42B+26, event bytes <=(2B+2)*1024. Existing depth64 remains unchanged. Addressable buffers and typed exhaustion are not evidence of usable full-capacity memory/runtime performance. The oracle calls unchanged Rust declare before its generated-text transport budget check and is explicitly not resource-qualified.

## Evidence and counts

The tracked JSON contains consumed-byte pins, exact unchanged Rust spans, tiny/full composition hashes, fixture corpus hash and explicit zero-execution counters. The permanent fixture generator materializes 174 prediction cases: all64 option combinations at one/two metrics; first/multiple/no State; traversal and diagnostic precedence; name-token collisions; B+1 input and generated>B budget cases. Thirteen Rust oracle and six HL candidate mutation specifications have unique source anchors and named witnesses. None was executed or killed. Prediction source/field tables are expectations, not independently fabricated AST evidence.

Independent source-only reviews covered traversal versus actual Rust; declaration catalog/merge; common option-aware event traversal; generated reference/TypeArena offsets; entry/composer capacity arithmetic; oracle identity/wire fixes; and comparator captured-byte pins. No remaining source-contract blocker was found. These reviews do not establish that either implementation compiles or matches at runtime. Model-based prose lint was not run under the no-model-request constraint.

Counts from the source audit:

- Compiler HL: 9785 -> 10365 lines; 580 new handwritten HL lines.
- New handwritten Python: 1019 lines; Rust oracle adapter template: 105 lines; new non-HL code total 1124 lines.
- Actual generated oracle: 1233 uncompiled Rust lines per profile, counted separately from handwritten code. Actual compiler Rust: 28094 -> 28094; zero removed. JSON/prose records are evidence, not implementation code.
- Preserved default branch ref `lane/climb-bounded-search` at `3bbec5bbf84de87c1907460b5f77aff582ebcf6a` and rejected experiment ref `lane/climb-rejected-search` at `2ef5f9fa200c4c455db04a6ad3a3722614cd12eb`; neither was changed.

## Commands actually run

Source/data checks only; the following final source-generation commands ran successfully. All outputs under output/ remain ignored and reproducible from tracked inputs.

```sh
python3 -B scripts/bootstrap-climb-declare-audit.py --out scripts/bootstrap-climb-declare-source.json
python3 -B scripts/bootstrap-climb-declare-build.py --profile tiny --out output/climb-declare/frozen/tiny.hl --manifest output/climb-declare/frozen/tiny-composition.json
python3 -B scripts/bootstrap-climb-declare-build.py --profile full --out output/climb-declare/frozen/full.hl --manifest output/climb-declare/frozen/full-composition.json
python3 -B scripts/bootstrap-climb-declare-oracle.py --profile tiny --out output/climb-declare/frozen/tiny-oracle.rs --manifest output/climb-declare/frozen/tiny-oracle.json
python3 -B scripts/bootstrap-climb-declare-oracle.py --profile full --out output/climb-declare/frozen/full-oracle.rs --manifest output/climb-declare/frozen/full-oracle.json
python3 -B scripts/bootstrap-climb-declare-fixtures.py --out output/climb-declare/frozen/fixtures --oracle-source output/climb-declare/frozen/full-oracle.rs
```

Python AST syntax parsing, exact extracted-span hashes, unchanged reserved paths/Rust count and `git diff --check` also passed. Earlier draft source compositions remain ignored; final hashes are in the tracked audit. No compiler check or semantic result is implied.

## Future actual qualification — NOT RUN

Run only after a separate heavy-slot grant, using installed offline toolchains. Preserve SHIPPY_REMOTE and CARGO_BUILD_RUSTC_WRAPPER. Stop on the first compiler/runtime mismatch; record a rejected result rather than relaxing capacities or falling back to Rust. The destination below must be fresh.

```sh
set -euo pipefail
export RUSTUP_TOOLCHAIN=1.99.0 SHIPPY_REMOTE_BUILD=0 CARGO_NET_OFFLINE=true CARGO_BUILD_JOBS=2
cargo build --release --locked
cargo build --release --locked --manifest-path hosts/native/Cargo.toml
mkdir -p output/climb-declare-qualified
for profile in tiny full; do
  dir="output/climb-declare-qualified/$profile"
  mkdir "$dir"
  python3 -B scripts/bootstrap-climb-declare-build.py --profile "$profile" --out "$dir/program.hl" --manifest "$dir/composition.json"
  python3 -B scripts/bootstrap-climb-declare-oracle.py --profile "$profile" --out "$dir/oracle.rs" --manifest "$dir/oracle-source.json"
  rustc --edition=2024 -O "$dir/oracle.rs" -o "$dir/oracle"
  target/release/hl check --target native-jsonl "$dir/program.hl" > "$dir/check.log"
  target/release/hl prove "$dir/program.hl" > "$dir/prove.log"
done
python3 -B scripts/bootstrap-climb-declare-fixtures.py --out output/climb-declare-qualified/fixtures --oracle-source output/climb-declare-qualified/full/oracle.rs
for profile in tiny full; do
  dir="output/climb-declare-qualified/$profile"
  for source in output/climb-declare-qualified/fixtures/[0-9]*.hl; do
    case_id="$(basename "$source" .hl)"
    target/release/hl run "$dir/program.hl" --handler declare --arg-file "$source" > "$dir/$case_id.candidate.jsonl"
    "$dir/oracle" "$source" > "$dir/$case_id.oracle"
    python3 -B scripts/bootstrap-climb-declare-compare.py --profile "$profile" --candidate-jsonl --candidate "$dir/$case_id.candidate.jsonl" --oracle "$dir/$case_id.oracle" --report "$dir/$case_id.comparison.json"
  done
done
```

Capture command receipts, executable/source/input hashes and caller process/memory limits before executing this future sequence. The frozen source fixture predictions must also be checked against observed results; byte parity alone does not validate hand-authored predictions. Apply each specified mutation only to a separate generated oracle/candidate copy and require its named witness to differ from the unchanged actual oracle. Report every surviving or noncompiling mutant explicitly, not as a kill.

Then run full-profile tracked HL corpus coverage with no exclusions (over-budget sources must produce the exact typed bound), separating parser errors, no-change, declarations and exhaustion. Include fragment seeds 0..63 from the pinned existing `scripts/bootstrap-front.py` `generated_seeds()` generator as a declared source-corpus extension, not claimed present coverage. This prepass is deterministic; N=0 executions here and no timing intervals are claimed.

Native follow-up must emit each qualified program as Wasm and exercise compile with the actual fixed host, compare the resulting output bytes through the same comparator, and separately qualify replay. For one real fixture after an interpreter pass:

```sh
profile=tiny
dir="$(pwd)/output/climb-declare-qualified/$profile"
source_file="$(pwd)/output/climb-declare-qualified/fixtures/000.hl"
target/release/hl emit --format wasm --target native-jsonl "$dir/program.hl" > "$dir/program.wasm"
args_json="$(python3 -c 'import json,sys; print(json.dumps(dict(input_path=sys.argv[1], output_path=sys.argv[2])))' "$source_file" "$dir/native.result")"
hosts/native/target/release/hl-host run --module "$dir/program.wasm" --journal "$dir/native-journal" --cwd "$dir" --handler compile --args "$args_json"
python3 -B scripts/bootstrap-climb-declare-compare.py --profile "$profile" --candidate "$dir/native.result" --oracle "$dir/000.oracle" --report "$dir/000.native-comparison.json"
```

Repeat with fresh journals for full and every admitted fixture; no native or replay result exists yet. Do not wire the canonical checker until actual tiny and full qualification succeeds and the complete checked-Globals expansion/lowering boundary is handled separately.
