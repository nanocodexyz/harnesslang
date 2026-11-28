import argparse
import importlib.util
import json
import pathlib
import struct
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


PROGRAM = module("check_program", "bootstrap-program.py")
ORACLE = module("check_oracle", "bootstrap-check-oracle.py")
FRONT = PROGRAM.FRONT
ABSENT = PROGRAM.ABSENT
SOURCE_BYTES_MAX = PROGRAM.SOURCE_BYTES_MAX
TYPE_WORDS = 5
RECORD_SIZES = (16, 8, 16, 8, 20)
PHASES = ("ok", "semantic_error", "parse_error", "lex_error", "unsupported", "bound")


def fixtures():
    valid = {
        "empty": "", "constants": "const zero: u64 = 0 const high: u64 = 18446744073709551615",
        "primitives": "type record = fields(u64, bool, text, call)",
        "text-values": 'type mode = "" | "quote\\\"" | "line\\n" | "é🙂"',
        "all-wrappers": "const cap: u64 = 2 type record = fields(list<known<maybe<text>>, cap>, blob<cap>)",
        "forward": "type front = carry(back) type back = end",
        "nominal": "type a = one type b = one type pair = pair(a, b)",
        "different-bounds": "const left: u64 = 1 const right: u64 = 1 type pair = pair(list<u64, left>, list<u64, right>)",
        "same-bound": "const cap: u64 = 1 type pair = pair(list<u64, cap>, list<u64, cap>)",
        "forward-bound": "type wrapped = wrap(list<u64, cap>) const cap: u64 = 1",
        "zero-bound": "const cap: u64 = 0 type wrapped = wrap(list<u64, cap>, blob<cap>)",
        "bound-u64-max": "const cap: u64 = 18446744073709551615 type wrapped = wrap(list<u64, cap>, blob<cap>)",
        "type-value-namespaces": "const count: u64 = 1 type count = count",
        "type-builtin-function-name": "type len = value",
        "underscore-type": "type _private = value",
    }
    invalid = {
        "constant-type": "const count: bool = 1", "duplicate-constant": "const count: u64 = 1 const count: u64 = 2",
        "builtin-constant": "const len: u64 = 1", "underscore-constant": "const _private: u64 = 1",
        "reserved-type": "type _climb_type = value const bad: bool = 1",
        "reserved-constant": "const bad: bool = 1 const _climb_later: u64 = 1",
        "duplicate-type": "type thing = a type thing = b", "builtin-type": "type u64 = value",
        "builtin-call": "type call = value", "builtin-reply": "type reply = value", "builtin-entry": "type entry = value",
        "unknown": "type record = value(missing)", "inner-before-bound": "type record = value(list<missing, missingcap>)",
        "unknown-capacity": "type record = value(list<u64, missingcap>)",
        "unknown-blob-bound": "type record = value(blob<missingcap>)",
        "reply-model": "type record = value(reply)", "entry-model": "type record = value(entry)",
        "duplicate-variant": "type record = value | value", "direct-cycle": "type recur = again(recur)",
        "indirect-cycle": "type first = a(second) type second = b(first)",
        "cycle-list": "const cap: u64 = 0 type recur = again(list<recur, cap>)",
        "cycle-known": "type recur = again(known<recur>)", "cycle-maybe": "type recur = again(maybe<recur>)",
        "cycle-wrappers": "const cap: u64 = 1 type first = a(list<known<second>, cap>) type second = b(maybe<first>)",
        "bytes": "const cap: u64 = 1 type record = value(bytes<cap>)",
        "bytes-wrapped": "const cap: u64 = 1 type record = value(list<maybe<bytes<cap>>, cap>)",
        "bytes-before-bound": "type record = value(list<bytes<missing>, missingcap>)",
        "duplicate-text": 'type mode = "x" | "x"',
        "duplicate-quote": 'type mode = "quote\\\"" | "quote\\\""',
        "duplicate-newline": 'type mode = "line\\n" | "line\\n"',
        "duplicate-unicode": 'type mode = "é🙂" | "é🙂"',
    }
    cases = [{"name": "declaration/" + name, "source": "harness sample\n" + source, "phase": "ok"}
             for name, source in sorted(valid.items())]
    cases.extend({"name": "semantic-invalid/" + name, "source": "harness sample\n" + source, "phase": "semantic_error"}
                 for name, source in sorted(invalid.items()))
    cases.extend({"name": "unsupported/" + case["name"].split("/", 1)[1], "source": case["source"], "phase": "unsupported"}
                 for case in PROGRAM.item_fixtures() if case["name"] not in ("item/empty", "item/const", "item/type-variants", "item/type-values"))
    cases.extend({"name": "parse-invalid/" + str(index), "source": source, "phase": "parse_error"}
                 for index, source in enumerate(("", "harness", "harness h type t = value()", "harness h const cap: u64 = name")))
    cases.extend({"name": "lexical/" + str(index), "source": source, "phase": "lex_error"}
                 for index, source in enumerate(("harness é", 'harness h type t = "bad', "harness h const cap: u64 = 18446744073709551616")))
    for wrappers, phase in ((PROGRAM.DEPTH_MAX - 1, "ok"), (PROGRAM.DEPTH_MAX, "parse_error")):
        source = "harness sample type wrapped = wrap(" + "known<" * wrappers + "u64" + ">" * wrappers + ")"
        cases.append({"name": "type-depth/" + str(wrappers + 1), "source": source, "phase": phase})
    return cases


def source_mutations():
    return (
        {"name": "nominal-sum-id", "before": "ct_record(ct_ir_sum, checked_sum, pg_absent, 0, 0)",
         "after": "ct_record(ct_ir_sum, ck_builtin_sums, pg_absent, 0, 0)",
         "case": "declaration/nominal"},
        {"name": "bound-identity", "before": "let canonical_name = ck_word(constants, start)",
         "after": "let canonical_name = ck_word(constants, 0)", "case": "declaration/different-bounds"},
        {"name": "resolve-error-precedence", "before": "ct_resolve_node(tokens, offsets, constants, sums, arena, node)",
         "after": "ct_resolve_node(tokens, offsets, constants, sums, arena, checked_count - 1 - node)",
         "case": "semantic-invalid/inner-before-bound"},
        {"name": "cycle-rejection", "before": "if cycle == 1 {", "after": "if cycle == 3 {",
         "case": "semantic-invalid/cycle-wrappers"},
    )


def protocol(data):
    if data.startswith(b"unsupported check declaration item "):
        kind = data.removeprefix(b"unsupported check declaration item ")
        if not kind.isdigit() or str(int(kind)).encode() != kind or int(kind) not in range(13, 26):
            raise ValueError("invalid unsupported declaration kind")
        return {"status": "unsupported", "kind": int(kind)}
    value = PROGRAM.protocol(data)
    if value["status"] == "ok":
        value["projection"] = projection(value["raw"])
    return value


def projection(raw):
    if len(raw) < 32 or raw[:4] != b"DCL1":
        raise ValueError("missing DCL1 projection header")
    version, name, *counts = struct.unpack_from("<7I", raw, 4)
    if version != 1 or name == ABSENT or counts[1] < 3:
        raise ValueError("invalid declaration projection header")
    if any(count > SOURCE_BYTES_MAX + 3 for count in counts):
        raise ValueError("declaration projection count exceeds source policy")
    if len(raw) != 32 + sum(count * size for count, size in zip(counts, RECORD_SIZES)):
        raise ValueError("declaration projection section lengths differ")
    cursor = 32
    sections = []
    for count, size in zip(counts, RECORD_SIZES):
        rows = [struct.unpack_from("<" + "I" * (size // 4), raw, cursor + index * size) for index in range(count)]
        sections.append(rows)
        cursor += count * size
    constants, sums, variants, fields, types = sections
    if any(row[3] != 0 for row in constants) or sums[:3] != [(ABSENT, 0)] * 3:
        raise ValueError("invalid constant/builtin sum records")
    for sum_id, token, first, count in variants:
        if sum_id >= len(sums) or first + count > len(fields) or token == ABSENT and sum_id != 0:
            raise ValueError("invalid variant record")
    constant_tokens = {row[0] for row in constants}
    for first, count in fields:
        if count == 0 or first + count > len(types):
            raise ValueError("invalid field type range")
        for index, (kind, sum_id, bound, low, high) in enumerate(types[first:first + count]):
            if kind not in range(1, 10) or (kind in (5, 6, 7)) != (index > 0):
                raise ValueError("invalid postfix type shape")
            if kind == 4:
                if sum_id >= len(sums):
                    raise ValueError("invalid nominal type reference")
            elif sum_id != ABSENT:
                raise ValueError("unexpected type sum reference")
            if kind in (5, 8, 9):
                if bound not in constant_tokens:
                    raise ValueError("unbound canonical constant reference")
            elif (bound, low, high) != (ABSENT, 0, 0):
                raise ValueError("unexpected type bound")
    return dict(zip(("constants", "sums", "variants", "fields", "type_nodes"), counts))


def pin_value(value, expected=None, relative=False):
    if not isinstance(value, dict) or set(value) != {"path", "bytes", "sha256"}:
        raise ValueError("invalid pinned evidence")
    path = pathlib.Path(value["path"])
    if path.is_absolute() == relative:
        raise ValueError("evidence pin path has wrong scope")
    resolved = (ROOT / path).resolve() if relative else path.resolve()
    if expected is not None and resolved != expected.resolve():
        raise ValueError("evidence pin names wrong input")
    canonical = str(resolved.relative_to(ROOT)) if relative else str(resolved)
    if str(path) != canonical or ORACLE.pin(resolved) != dict(value, path=str(resolved)):
        raise ValueError("evidence pin changed or noncanonical: " + str(path))
    return FRONT.pin(resolved)


def pin_inventory(values, paths, relative=False):
    if not isinstance(values, list) or len(values) != len(paths):
        raise ValueError("pinned input inventory differs")
    remaining = {str(path.resolve()) for path in paths}
    pins = []
    for value in values:
        if not isinstance(value, dict) or not isinstance(value.get("path"), str):
            raise ValueError("invalid input evidence")
        path = (ROOT / value["path"]).resolve() if relative else pathlib.Path(value["path"]).resolve()
        if str(path) not in remaining:
            raise ValueError("missing, duplicate or unexpected pinned input")
        pins.append(pin_value(value, path, relative))
        remaining.remove(str(path))
    return pins


def provenance(args):
    composition = json.loads(args.composition.read_bytes())
    if composition.get("kind") != "HL source composition only; no checker execution" or composition.get("full_checker") is not False:
        raise ValueError("invalid checker composition")
    paths = [ROOT / "scripts/bootstrap-check-build.py", ROOT / "scripts/bootstrap-program-build.py"]
    paths.extend(ROOT / "compiler/front" / name for name in ("parse-expr.hl", "parse-type.hl", "parse-common.hl", "parse-stmt.hl", "parse-program.hl"))
    paths.extend(ROOT / "compiler/check" / name for name in ("common.hl", "type.hl", "declare.hl"))
    pins = pin_inventory(composition.get("inputs"), paths, True)
    pins.append(pin_value(composition.get("output"), args.program))
    composer = module("check_composer", "bootstrap-check-build.py")
    consumed = {path: path.read_bytes() for path in paths}
    if composer.compose(consumed, ROOT / "scripts/bootstrap-program-build.py") != args.program.read_bytes():
        raise ValueError("checker source differs from actual HL composition")
    oracle = json.loads(args.oracle_manifest.read_bytes())
    if oracle.get("kind") != "actual Rust declaration prefix oracle" or oracle.get("passes") != ["climb::reserved", "constants", "sums"]:
        raise ValueError("invalid actual semantic oracle manifest")
    source_paths = [ROOT / "scripts/bootstrap-check-oracle.py", ORACLE.TEMPLATE, ORACLE.CHECK, ORACLE.CLIMB, ORACLE.PROGRAM_ORACLE]
    paths = sorted(set(source_paths + ORACLE.rust_sources() + [ORACLE.RLIB]))
    pins.extend(pin_inventory(oracle.get("inputs"), paths))
    pins.append(pin_value(oracle.get("rlib"), ORACLE.RLIB))
    generated = pathlib.Path(oracle["generated"]["path"])
    pins.append(pin_value(oracle["generated"], generated))
    expected_source, entities = ORACLE.generate({path: path.read_bytes() for path in source_paths})
    if generated.read_bytes() != expected_source or oracle.get("extracted_entities") != entities:
        raise ValueError("oracle source is not exact current extraction")
    built = oracle.get("oracle_build")
    if not isinstance(built, dict) or type(built.get("returncode")) is not int or built["returncode"] != 0:
        raise ValueError("oracle manifest lacks successful pinned compilation")
    pins.append(pin_value(built.get("executable"), args.oracle))
    command = built.get("command")
    if not isinstance(command, list) or len(command) != 10:
        raise ValueError("invalid oracle compiler command")
    rustc = pathlib.Path(command[0])
    sysroot = rustc.parent.parent
    expected_command = [str(rustc), "--edition=2024", "-O", "--sysroot", str(sysroot), "--extern", "harnesslang=" + str(ORACLE.RLIB), str(generated), "-o", str(args.oracle)]
    if command != expected_command:
        raise ValueError("oracle compiler command differs")
    tools = [rustc, *sorted((sysroot / "lib").rglob("*.rlib")), *sorted((sysroot / "lib").rglob("*.so*"))]
    pins.extend(pin_inventory(built.get("tools"), sorted({value.resolve() for value in tools})))
    pins.extend(pin_value(built.get(name)) for name in ("stdout", "stderr"))
    pins.extend(FRONT.pin(path) for path in (args.composition, args.oracle_manifest))
    return pins


def compare(args, case, directory, programs, modules):
    source = directory / "source.hl"
    expected = PROGRAM.run(args, directory, "oracle", [args.oracle, source])
    oracle = protocol(expected)
    phase = PROGRAM.run(args, directory, "oracle-phase", [args.oracle, "phase", source]).decode("ascii")
    status = oracle["status"]
    if phase not in PHASES or ("error" if phase in ("parse_error", "semantic_error") else phase) != status:
        raise ValueError("oracle phase/status mismatch")
    if case.get("phase", phase) != phase:
        raise ValueError("permanent fixture disagrees with actual Rust phase: " + case["name"])
    expected_tokens = PROGRAM.run(args, directory, "oracle-tokens", [args.oracle, "tokens", source])
    tokens = PROGRAM.interpret(args, directory, "lexer", programs["lexer"], "tokenize", source)
    actual_tokens = tokens.read_bytes()
    lexical = FRONT.protocol(actual_tokens, source.stat().st_size)
    lexically_valid = lexical["status"] == "ok"
    if lexically_valid and actual_tokens != expected_tokens:
        raise ValueError("HL lexer disagrees with actual Rust canonical tokens")
    expected_lexical = PROGRAM.lexical_expectation(oracle) if status == "lex_error" else expected
    if not lexically_valid and expected_tokens != expected:
        raise ValueError("actual Rust lexical/semantic phase diagnostics disagree")
    semantic = phase in ("ok", "semantic_error")
    result = {"name": case["name"], "phase": phase, "oracle_status": status,
              "oracle_foundation_executed": semantic, "HL_checker_semantic_executed": semantic,
              "HL_parser_executed": lexically_valid, "native_executed": args.host is not None,
              "unsupported_is_semantic_pass": False,
              "phase_basis": "actual Rust oracle phase and fixed HL scope order; not runtime instrumentation"}
    if status == "ok":
        result["projection"] = oracle["projection"]
    if lexically_valid:
        actual = PROGRAM.interpret(args, directory, "checker", programs["checker"], "check", tokens)
        result["interpreter_match"] = actual.read_bytes() == expected
    else:
        result["interpreter_match"] = actual_tokens == expected_lexical
    if args.host is not None:
        native_tokens = PROGRAM.native(args, directory, "lexer-native", modules["lexer"], source)
        result["native_lexer_match"] = native_tokens.read_bytes() == actual_tokens
        if lexically_valid:
            actual = PROGRAM.native(args, directory, "checker-native", modules["checker"], native_tokens)
            result["native_checker_match"] = actual.read_bytes() == expected
        else:
            result["native_lexical_match"] = native_tokens.read_bytes() == expected_lexical
    result["passed"] = all(result.get(key, True) for key in ("interpreter_match", "native_lexer_match", "native_checker_match", "native_lexical_match"))
    FRONT.write_json(directory / "result.json", result)
    return result


def execute(args, cases, programs, modules):
    results = []
    for index, case in enumerate(cases):
        directory = args.out / "cases" / str(index)
        try:
            result = compare(args, case, directory, programs, modules)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
            result = {"name": case["name"], "passed": False, "failure": str(error)}
            FRONT.write_json(directory / "result.json", result)
        results.append(result)
    return results


def mutate(args, index, mutation, cases, programs, modules):
    directory = args.out / "mutations" / str(index)
    directory.mkdir(parents=True)
    original = programs["checker"].read_text()
    before = mutation["before"]
    if original.count(before) != 1:
        raise ValueError("missing or ambiguous semantic mutation anchor: " + mutation["name"])
    changed = directory / "mutated.hl"
    changed.write_text(original.replace(before, mutation["after"]))
    PROGRAM.run(args, directory, "check", [args.hl, "check", changed])
    PROGRAM.run(args, directory, "prove", [args.hl, "prove", changed])
    changed_programs = dict(programs, checker=changed)
    changed_modules = dict(modules)
    if args.host is not None:
        wasm = directory / "mutated.wasm"
        wasm.write_bytes(PROGRAM.run(args, directory, "emit", [args.hl, "emit", "--format", "wasm", "--target", "native-jsonl", changed]))
        changed_modules["checker"] = wasm
    case = next(case for case in cases if case["name"] == mutation["case"])
    pipeline = directory / "pipeline"
    pipeline.mkdir()
    (pipeline / "source.hl").write_text(case["source"])
    result = compare(args, case, pipeline, changed_programs, changed_modules)
    detected = {"name": mutation["name"], "interpreter_caught": not result["interpreter_match"],
                "native_executed": args.host is not None, "mutated_source": FRONT.pin(changed)}
    if args.host is not None:
        detected["native_caught"] = result["native_lexer_match"] and not result["native_checker_match"]
    detected["passed"] = detected["interpreter_caught"] and detected.get("native_caught", True)
    FRONT.write_json(directory / "result.json", detected)
    return detected


def arguments():
    parser = argparse.ArgumentParser(description="Compare HL lexer -> internal HL parser -> Const/Type declarations against exact actual Rust helpers; unsupported is not a semantic pass.")
    for name in ("hl", "oracle", "oracle-manifest", "program", "composition", "out"):
        parser.add_argument("--" + name, required=True, type=pathlib.Path)
    parser.add_argument("--host", type=pathlib.Path)
    parser.add_argument("--lexer-program", type=pathlib.Path, default=ROOT / "compiler/front/lex.hl")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--seconds-max", type=int, default=FRONT.PROCESS_SECONDS_MAX)
    args = parser.parse_args()
    for name, value in vars(args).items():
        if isinstance(value, pathlib.Path):
            setattr(args, name, value.resolve())
    if args.seconds_max < 1 or args.seconds_max > FRONT.PROCESS_SECONDS_MAX:
        raise ValueError("process timeout exceeds caller policy")
    return args


def selection(args, tracked):
    available = fixtures() + tracked
    if len({case["name"] for case in available}) != len(available):
        raise ValueError("duplicate case names")
    if not args.case:
        return available
    wanted = set(args.case)
    missing = wanted - {case["name"] for case in available}
    if missing:
        raise ValueError("unknown cases: " + str(sorted(missing)))
    return [case for case in available if case["name"] in wanted]


def finish_pins(pins, inputs, tracked):
    PROGRAM.verify_pins(pins + [value["input"] for value in inputs])
    if [case["origin"] for case in PROGRAM.inventory()] != tracked:
        raise ValueError("tracked HL inventory changed during run")


def execute_run(args, cases, programs, pins, tracked, inputs, manifest_pin):
    module_pins = []
    try:
        PROGRAM.verify_pins(pins)
        modules = PROGRAM.prepare(args, programs)
        module_pins = [FRONT.pin(path) for path in modules.values()]
        module_manifest = args.out / "modules.json"
        FRONT.write_json(module_manifest, module_pins)
        module_pins.append(FRONT.pin(module_manifest))
        results = execute(args, cases, programs, modules)
        failures = [value for value in results if not value["passed"]]
        mutations = []
        if not failures and not args.case:
            for index, mutation in enumerate(source_mutations()):
                mutations.append(mutate(args, index, mutation, cases, programs, modules))
        success = not failures and all(value["passed"] for value in mutations)
        if not args.case:
            success = success and len(mutations) == len(source_mutations())
        counts = {phase: sum(value.get("phase") == phase for value in results) for phase in PHASES}
        summary = {"cases": len(results), "exact_pipeline_comparisons": len(results) - len(failures),
                   "valid_declaration_cases": counts["ok"], "semantic_error_cases": counts["semantic_error"],
                   "parse_error_cases": counts["parse_error"], "lexical_error_cases": counts["lex_error"],
                   "unsupported_boundary_comparisons": counts["unsupported"], "source_bound_cases": counts["bound"],
                   "unsupported_is_semantic_pass": False, "failures": failures, "source_mutations": mutations,
                   "scope": "strict model-free Const/Type semantic foundation only", "full_checker": False,
                   "compiler_bootstrap_equivalence": False, "native_executed": args.host is not None,
                   "subset": bool(args.case), "acceptance_scope": not args.case and args.host is not None,
                   "manifest": manifest_pin, "success": success}
        FRONT.write_json(args.out / "summary.json", summary)
        print("bootstrap-check: " + str(summary["exact_pipeline_comparisons"]) + "/" + str(len(results)) +
              " exact comparisons; " + str(counts["ok"]) + " valid declarations; " + str(counts["unsupported"]) + " unsupported, NOT semantic passes")
        return 0 if success else 1
    finally:
        finish_pins(pins + module_pins + [manifest_pin], inputs, tracked)


def main():
    args = arguments()
    pins = provenance(args)
    if args.out.exists() and any(args.out.iterdir()):
        raise ValueError("output directory must be empty; preserving prior evidence")
    args.out.mkdir(parents=True, exist_ok=True)
    tracked_cases = PROGRAM.inventory()
    tracked = [case["origin"] for case in tracked_cases]
    cases = selection(args, tracked_cases)
    programs = {"lexer": args.lexer_program, "checker": args.program}
    own_paths = [pathlib.Path(__file__), ROOT / "scripts/bootstrap-check.sh", ROOT / "scripts/bootstrap-program.py",
                 ROOT / "scripts/bootstrap-front.py", args.hl, *programs.values()]
    if args.host is not None:
        own_paths.append(args.host)
    pins.extend(FRONT.pin(path) for path in own_paths)
    copies = []
    for name, path in (("composition", args.composition), ("oracle", args.oracle_manifest)):
        copy = args.out / (name + "-provenance.json")
        copy.write_bytes(path.read_bytes())
        copies.append(FRONT.pin(copy))
    pins.extend(copies)
    inputs = PROGRAM.preserve_cases(args, cases)
    oversized = [value for value in tracked if value["source_bytes"] > SOURCE_BYTES_MAX]
    manifest = {"scope": "HL lexer -> internal HL whole-program parser -> strict Const/Type declarations",
                "full_checker": False, "compiler_bootstrap_equivalence": False, "wire": "DCL1",
                "unsupported_is_semantic_pass": False, "source_bytes_max": SOURCE_BYTES_MAX,
                "tracked_inventory": tracked, "excluded_tracked_sources": [], "oversized_tracked_sources": oversized,
                "tracked_selected": sum("origin" in case for case in cases), "subset": bool(args.case),
                "native_executed": args.host is not None, "pins": pins, "inputs": inputs,
                "process_seconds_max": args.seconds_max, "source_mutations": list(source_mutations())}
    manifest_path = args.out / "manifest.json"
    FRONT.write_json(manifest_path, manifest)
    if oversized:
        raise ValueError("tracked source exceeds unchanged source policy; no exclusions")
    return execute_run(args, cases, programs, pins, tracked, inputs, FRONT.pin(manifest_path))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        print("bootstrap-check: " + str(error), file=sys.stderr)
        sys.exit(1)
