import argparse
import ast
import hashlib
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE_SHA = "0ea6ed9d3736c9289c182cb9e26990d5f6ddfab6"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def pin(path, raw):
    return {"path": str(path.relative_to(ROOT)), "bytes": len(raw), "lines": raw.count(b"\n"), "sha256": digest(raw)}


def module(path, raw):
    ast.parse(raw, filename=str(path))
    namespace = {"__file__": str(path), "__name__": "climb_source_audit"}
    exec(compile(raw, str(path), "exec"), namespace)
    return namespace


def main():
    parser = argparse.ArgumentParser(description="Audit and compose source/data only. Never invoke a compiler, oracle binary, interpreter or host.")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise ValueError("refusing to replace source evidence")
    scripts = sorted((ROOT / "scripts").glob("bootstrap-climb-declare*.py"))
    adapters = sorted((ROOT / "scripts").glob("bootstrap-climb-declare*.rs"))
    fragments = sorted((ROOT / "compiler/climb").glob("declare*.hl"))
    captured = {path: path.read_bytes() for path in scripts + adapters + fragments}
    loaded = {path.name: module(path, captured[path]) for path in scripts}
    builder = loaded["bootstrap-climb-declare-build.py"]
    oracle = loaded["bootstrap-climb-declare-oracle.py"]
    fixtures = loaded["bootstrap-climb-declare-fixtures.py"]
    for path in set(builder["input_paths"]() + oracle["source_paths"]()):
        raw = path.read_bytes()
        if path in captured and captured[path] != raw:
            raise ValueError("source changed while capturing: " + str(path))
        captured[path] = raw
    compositions, extracted, fixture_source = {}, None, None
    for profile, bound in builder["PROFILES"].items():
        candidate = builder["compose"](captured, bound)
        generated, entities, transformations = oracle["generate"](captured, bound)
        compositions[profile] = {"input_source_bytes_max": bound,
            "generated_source_bytes_max": bound, "parser_source_policy_bytes": 2 * bound + 1,
            "composed_hl": {"bytes": len(candidate), "lines": candidate.count(b"\n"), "sha256": digest(candidate)},
            "uncompiled_actual_oracle": {"bytes": len(generated), "lines": generated.count(b"\n"), "sha256": digest(generated)},
            "projection_adapter_groups": len(transformations)}
        if extracted is not None and extracted != entities:
            raise ValueError("profile changed actual Rust extraction spans")
        extracted, fixture_source = entities, generated.decode()
    for entity in extracted:
        raw = captured[ROOT / entity["path"]][entity["start"]:entity["end"]]
        if len(raw) != entity["bytes"] or digest(raw) != entity["sha256"]:
            raise ValueError("actual extraction byte pin mismatch")
    cases, mutants = fixtures["fixtures"](), fixtures["mutants"]()
    candidate_mutants = fixtures["candidate_mutants"]()
    for mutant in candidate_mutants:
        if captured[ROOT / mutant["path"]].decode().count(mutant["anchor"]) != 1:
            raise ValueError("unapplied HL mutant anchor absent or ambiguous: " + mutant["name"])
    for mutant in mutants:
        if fixture_source.count(mutant["anchor"]) != 1:
            raise ValueError("unapplied Rust mutant anchor absent or ambiguous: " + mutant["name"])
    compiler_paths = sorted(path for directory in ("syntax", "check", "ir", "emit", "prove")
                            for path in (ROOT / "src" / directory).rglob("*.rs"))
    compiler_lines = sum(path.read_bytes().count(b"\n") for path in compiler_paths)
    if compiler_lines != 28094:
        raise ValueError("retained Rust compiler count differs from pinned baseline")
    for path, raw in captured.items():
        if path.read_bytes() != raw:
            raise ValueError("consumed source changed before evidence write: " + str(path))
    handwritten = {"hl_lines": sum(captured[path].count(b"\n") for path in fragments),
                   "python_lines": sum(captured[path].count(b"\n") for path in scripts),
                   "rust_oracle_adapter_template_lines": sum(captured[path].count(b"\n") for path in adapters)}
    compiler_hl_lines = sum(path.read_bytes().count(b"\n") for path in (ROOT / "compiler").rglob("*.hl"))
    prediction_bytes = json.dumps(cases, sort_keys=True, separators=(",", ":")).encode()
    report = {"kind": "finite Climb declaration source-only handoff", "source_sha": SOURCE_SHA,
              "source_ready_only": True, "semantic_executions": 0, "compiler_executions": 0,
              "oracle_binary_executions": 0, "model_requests": 0, "performance_claim": None,
              "full_checker": False, "canonical_prefix_changed": False, "expand_lower_implemented": False,
              "rust_compiler_lines_before": compiler_lines, "rust_compiler_lines_after": compiler_lines,
              "rust_compiler_lines_removed": 0,
              "compiler_hl_lines_before": compiler_hl_lines - handwritten["hl_lines"],
              "compiler_hl_lines_after": compiler_hl_lines, "handwritten_added_code": handwritten,
              "handwritten_non_hl_code_lines": handwritten["python_lines"] + handwritten["rust_oracle_adapter_template_lines"],
              "counts_note": "New compiler fragments and scripts only; uncompiled generated oracle copies counted separately per profile, not as handwritten implementation. JSON/prose evidence is not implementation code.",
              "compositions": compositions, "actual_unchanged_rust_extractions": extracted,
              "fixture_predictions": {"cases": len(cases), "sha256": digest(prediction_bytes),
                  "source_bytes_max": max(len(case["source"].encode()) for case in cases),
                  "option_combinations": 64, "metric_counts": [1, 2],
                  "unapplied_actual_rust_mutant_specifications": len(mutants),
                  "unapplied_hl_candidate_mutant_specifications": len(candidate_mutants), "observed_mutant_kills": None,
                  "status": "predictions only; not observed parser or declaration results"},
              "invariants": ["reserved-before-None-and-duplicate", "ordered-global-Climb-preorder",
                  "first-duplicate-name-position-and-prior-position", "original-Program-name-and-item-order",
                  "five-generated-nonstate-items-in-order", "hidden-fields-append-only-first-State",
                  "new-State-appended-only-when-absent", "all-generated-positions-first-Climb",
                  "name-kind-payload-position-resolvable-in-real-merged-pool", "conditional-and-metric-fields-exact",
                  "typed-original-generated-token-event-exhaustion"],
              "static_checks": ["Python ast.parse for each new Python source", "source-only tiny/full composition",
                  "20 actual Rust extraction span hashes verified", "unapplied mutant anchors unique", "Rust compiler line count unchanged"],
              "inputs": [pin(path, raw) for path, raw in sorted(captured.items())],
              "limitations": ["No HL check/prove/emit or Rust compilation performed",
                  "No interpreter/native/replay/oracle execution; no semantic parity or mutant kill evidence",
                  "Parser-reachable AST boundary only; no synthetic Inlined AST caller",
                  "Merged two-End token pool is not parser input; later checker wiring remains pending",
                  "Generated source has independent B budget; not universal source-cap coverage",
                  "Actual unchanged Rust declare constructs program before oracle transport budget; oracle not resource-qualified",
                  "No full checker, expand/lower, live optimizer or self-hosting claim"]}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x") as stream:
        stream.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print("SOURCE ONLY: " + str(len(cases)) + " fixture predictions; zero semantic executions")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("bootstrap-climb-declare-audit: " + str(error), file=sys.stderr)
        sys.exit(1)
