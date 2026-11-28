import argparse
import importlib.util
import json
import pathlib
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("bootstrap_front", ROOT / "scripts/bootstrap-front.py")
FRONT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(FRONT)
DEPTH_MAX = 64
SOURCE_BYTES_MAX = FRONT.SOURCE_BYTES_MAX


def fixtures():
    expressions = {
        "number": "18446744073709551615", "hex": "0xff_ff", "byte": r"'\n'",
        "text": r'"a\n\"\\🙂é"', "boolean": "true", "false": "false", "name": "value",
        "empty-list": "[]", "group": "(value)", "sum-product": "1 + 2 * 3",
        "product-sum": "1 * 2 + 3", "left-associative": "9 - 3 - 1",
        "division": "12 / 3 % 2", "concat": '"a" ++ "b" + value',
        "comparison": "a + b * c <= d - e", "not-equal": "a != b",
        "less": "a < b", "greater": "a > b", "greater-equal": "a >= b", "not-comparison": "not a == b",
        "logic": "not a and b or c", "with": "entries with item + 1",
        "with-logic": "a or b with c and d", "index": "entries[1 + 2].field[0]",
        "keyword-field": "value.return", "take": "take events", "take-name": "take",
        "call-empty": "f()", "call": "f(a, 1 + b, g(c))", 
        "wait-bound": "wait(delay) at most delay_max", "hold-bound": "hold() at most hold_max",
        "call-mode": "infer(context) mode fast", "call-settings": "infer(x) with { temperature: 1, limit: f(2) }",
        "call-all": "wait(x) at most delay_max mode fast with { temperature: a + b }",
        "call-postfix": "f(a)[0].value", "call-with": "f(a) with entry",
        "multiline": '\n ("🙂" ++\n "é").field',
    }
    invalid_expressions = {
        "empty": "", "keyword": "return", "unary-minus": "-1", "missing-right": "a +",
        "comparison-chain": "a < b < c", "with-chain": "a with b with c",
        "group-unclosed": "(a", "list-nonempty": "[1]", "index-empty": "a[]",
        "index-unclosed": "a[0", "field-missing": "a.", "field-number": "a.0",
        "call-trailing": "f(a,)", "call-unclosed": "f(a", "call-comma": "f(,)", "call-keyword": "f(return)",
        "call-result": "f()(x)", "member-call": "a.b()", "settings-empty": "f() with {}",
        "settings-no-close": "f() with { x: 1", "wait-no-most": "wait() at 2",
        "settings-no-colon": "f() with { x 1 }", "settings-no-value": "f() with { x: }",
        "wait-numeric-bound": "wait(x) at most 2", "take-keyword": "take return",
        "extra-token": "1 2", "mode-keyword": "f() mode return",
    }
    types = {
        "named": "u64", "custom": "entry", "plain-known": "known", "plain-maybe": "maybe",
        "plain-blob": "blob", "plain-bytes": "bytes", "known": "known<text>",
        "maybe": "maybe<entry>", "list": "list<entry, entries_max>", "blob": "blob<bytes_max>",
        "bytes": "bytes<bytes_max>", "nested": "known<maybe<list<bytes<size_max>, entries_max>>>",
        "multiline": "\nlist<\n maybe<entry>,\n entries_max\n>",
    }
    invalid_types = {
        "empty": "", "keyword": "return", "list-plain": "list", "list-no-capacity": "list<u64>",
        "list-numeric-capacity": "list<u64, 4>", "list-keyword-capacity": "list<u64, return>",
        "list-no-element": "list<, cap>", "list-no-comma": "list<u64 cap>",
        "list-no-close": "list<u64, cap", "known-empty": "known<>", "maybe-empty": "maybe<>",
        "blob-numeric": "blob<4>", "bytes-numeric": "bytes<4>", "blob-keyword": "blob<list>",
        "blob-empty": "blob<>", "bytes-empty": "bytes<>", "extra-type": "u64 text",
        "unknown-generic": "entry<u64>", "extra-close": "maybe<u64>>", "known-comma": "known<u64, cap>",
    }
    cases = []
    for component, valid, invalid in (("expr", expressions, invalid_expressions), ("type", types, invalid_types)):
        for accepted, table in ((True, valid), (False, invalid)):
            for name, source in sorted(table.items()):
                cases.append({"name": f"{component}/{name}", "component": component,
                              "source": source, "accepted": accepted})
    return cases


def depth_fixtures():
    cases = []
    for count in (DEPTH_MAX - 2, DEPTH_MAX - 1, DEPTH_MAX, DEPTH_MAX + 1):
        for kind, source in (("group", "(" * count + "x" + ")" * count),
                             ("not", "not " * count + "x"),
                             ("sum", "x" + " + x" * count),
                             ("postfix", "x" + ".x" * count),
                             ("call", "f(" * count + "x" + ")" * count)):
            cases.append({"name": f"expr/depth-{kind}-{count}", "component": "expr",
                          "source": source, "accepted": count < DEPTH_MAX})
        cases.append({"name": f"type/depth-{count}", "component": "type",
                      "source": "known<" * count + "u64" + ">" * count,
                      "accepted": count < DEPTH_MAX})
    return cases


def selected_fragments():
    declarations = (
        ("compiler/front/lex.hl", "expr", "(number_max - decoded) / radix"),
        ("compiler/front/lex.hl", "expr", "source[at]"),
        ("compiler/front/lex.hl", "type", "list<u64, scan_fields_max>"),
        ("compiler/front/lex.hl", "type", "bytes<source_bytes_max>"),
        ("examples/agent.hl", "expr", "len(context) + 1 + turn_steps_max * (1 + calls_per_step_max) <= context_entries_max"),
        ("examples/agent.hl", "type", "list<entry, context_entries_max>"),
        ("examples/codex_agent.hl", "expr", "wait(after_ms) at most retry_after_max_ms"),
    )
    cases = []
    for index, (relative, component, fragment) in enumerate(declarations):
        path = ROOT / relative
        if fragment not in path.read_text():
            raise ValueError(f"selected fragment absent from {relative}: {fragment}")
        cases.append({"name": f"{component}/source-{index}", "component": component,
                      "source": fragment, "accepted": True,
                      "origin": {"path": relative, "sha256": FRONT.digest(path.read_bytes()), "fragment": fragment}})
    return cases


def arguments():
    parser = argparse.ArgumentParser(description=(
        "Execute the actual HL lexer, feed its canonical token bytes into the HL expression/type "
        "arena parsers, and compare with the actual Rust parser's AST projection. No builds, paid "
        "requests, timing measurements or automatic corpus scans. Native coverage requires --host."))
    parser.add_argument("--hl", required=True, type=pathlib.Path)
    parser.add_argument("--oracle", required=True, type=pathlib.Path)
    parser.add_argument("--out", required=True, type=pathlib.Path)
    parser.add_argument("--host", type=pathlib.Path)
    parser.add_argument("--component", choices=("expr", "type", "all"), default="all")
    parser.add_argument("--case", action="append", default=[], help="exact fixture name; repeat to select a bounded subset")
    parser.add_argument("--seconds-max", type=int, default=FRONT.PROCESS_SECONDS_MAX)
    args = parser.parse_args()
    if args.seconds_max < 1:
        parser.error("--seconds-max must be a positive caller bound")
    for field in ("hl", "oracle", "out", "host"):
        value = getattr(args, field)
        if value is not None:
            setattr(args, field, value.resolve())
    return args


def run(args, directory, name, command):
    return FRONT.command(command, directory, name, args.seconds_max)


def interpret(args, directory, name, program, handler, source):
    run(args, directory, name, [args.hl, "run", program, "--handler", handler, "--arg-file", source])
    result = FRONT.finished(directory / (name + ".stdout"))
    path = directory / (name + ".result")
    path.write_bytes(result)
    return path


def native(args, directory, name, module, source):
    target = directory / (name + ".result")
    run(args, directory, name, [args.host, "run", "--module", module,
        "--journal", directory / (name + ".journal"), "--cwd", directory, "--handler", "compile",
        "--args", json.dumps({"input_path": str(source), "output_path": str(target)})])
    if not target.is_file():
        raise ValueError(f"native handler did not write {target}")
    return target


def prepare(args, programs):
    if args.out.exists() and any(args.out.iterdir()):
        raise ValueError("output directory must be empty; preserve earlier evidence")
    args.out.mkdir(parents=True, exist_ok=True)
    modules = {}
    for name, program in programs.items():
        run(args, args.out, name + "-check", [args.hl, "check", program])
        run(args, args.out, name + "-prove", [args.hl, "prove", program])
        if args.host is not None:
            module = args.out / (name + ".wasm")
            module.write_bytes(run(args, args.out, name + "-emit", [args.hl, "emit", "--format", "wasm",
                "--target", "native-jsonl", program]))
            modules[name] = module
    return modules


def compare(args, case, directory, programs, modules):
    directory.mkdir(parents=True)
    source = directory / "source.hl"
    source.write_text(case["source"])
    FRONT.write_json(directory / "input.json", case)
    expected = run(args, directory, "oracle", [args.oracle, case["component"], source])
    expected_status = "ok" if case["accepted"] else "error"
    if expected.decode().split(" ", 1)[0] != expected_status:
        raise ValueError(f"fixture disagrees with actual Rust parser: {case['name']}: {expected!r}")
    token_path = interpret(args, directory, "lexer", programs["lexer"], "tokenize", source)
    if FRONT.protocol(token_path.read_bytes(), len(source.read_bytes()))["status"] != "ok":
        raise ValueError(f"parser fixture rejected by HL lexer: {case['name']}")
    actual = interpret(args, directory, "parser", programs[case["component"]], "parse", token_path)
    result = {"name": case["name"], "expected": expected.decode(),
              "interpreter_match": actual.read_bytes() == expected, "native_executed": args.host is not None}
    if args.host is not None:
        native_tokens = native(args, directory, "lexer-native", modules["lexer"], source)
        result["native_lexer_match"] = native_tokens.read_bytes() == token_path.read_bytes()
        native_arena = native(args, directory, "parser-native", modules[case["component"]], native_tokens)
        result["native_parser_match"] = native_arena.read_bytes() == expected
    result["passed"] = all(result.get(key, True) for key in
                           ("interpreter_match", "native_lexer_match", "native_parser_match"))
    FRONT.write_json(directory / "result.json", result)
    return result


def source_mutations():
    return (
        {"name": "expr/operator-code", "component": "expr", "source": "1 + 2 * 3", "accepted": True,
         "before": "record(node_binary, pending, opcode, left, result, missing, missing, missing)",
         "after": "record(node_binary, pending, 1, left, result, missing, missing, missing)"},
        {"name": "expr/name-kind", "component": "expr", "source": "value", "accepted": True,
         "before": "emitted = leaf(node_name, current)", "after": "emitted = leaf(node_text, current)"},
        {"name": "type/capacity-reference", "component": "type", "source": "list<u64, capacity>", "accepted": True,
         "before": "  push out word_out(capacity)", "after": "  push out word_out(head)"},
        {"name": "type/depth-diagnostic", "component": "type", "accepted": False,
         "source": "known<" * DEPTH_MAX + "u64" + ">" * DEPTH_MAX,
         "before": "  if not complete { return failure(tokens, at, error_depth) }",
         "after": "  if not complete { return failure(tokens, at, error_type) }"},
    )


def mutation_compare(args, mutation, index, programs, modules):
    directory = args.out / "mutations" / str(index)
    directory.mkdir(parents=True)
    component = mutation["component"]
    original = programs[component].read_text()
    if original.count(mutation["before"]) != 1:
        raise ValueError(f"source mutation anchor changed: {mutation['name']}")
    program = directory / "mutated.hl"
    program.write_text(original.replace(mutation["before"], mutation["after"]))
    run(args, directory, "check", [args.hl, "check", program])
    changed_programs = dict(programs, **{component: program})
    changed_modules = dict(modules)
    if args.host is not None:
        module = directory / "mutated.wasm"
        module.write_bytes(run(args, directory, "emit", [args.hl, "emit", "--format", "wasm",
            "--target", "native-jsonl", program]))
        changed_modules[component] = module
    comparison = compare(args, mutation, directory / "pipeline", changed_programs, changed_modules)
    result = {"name": mutation["name"], "interpreter_caught": not comparison["interpreter_match"],
              "native_executed": args.host is not None}
    if args.host is not None:
        result["native_caught"] = comparison["native_lexer_match"] and not comparison["native_parser_match"]
    result["passed"] = result["interpreter_caught"] and result.get("native_caught", True)
    FRONT.write_json(directory / "result.json", result)
    return result


def keyword_fixtures():
    keywords = ("harness code const type tool model state on let push clear keep if else match loop "
                "for return true false and or not list effect invariant requires").split()
    cases = []
    for keyword in keywords:
        cases.append({"name": "type/keyword-" + keyword, "component": "type", "source": keyword, "accepted": False})
        cases.append({"name": "expr/field-" + keyword, "component": "expr", "source": "value." + keyword, "accepted": True})
    return cases


def main():
    args = arguments()
    all_programs = {"lexer": ROOT / "compiler/front/lex.hl", "expr": ROOT / "compiler/front/parse-expr.hl",
                    "type": ROOT / "compiler/front/parse-type.hl"}
    programs = {key: value for key, value in all_programs.items() if key == "lexer" or args.component in ("all", key)}
    cases = fixtures() + depth_fixtures() + keyword_fixtures() + selected_fragments()
    cases = [case for case in cases if args.component in ("all", case["component"])]
    if args.case:
        requested = set(args.case)
        absent = requested - {case["name"] for case in cases}
        if absent:
            raise ValueError(f"unknown fixtures: {sorted(absent)}")
        cases = [case for case in cases if case["name"] in requested]
    modules = prepare(args, programs)
    pins = [FRONT.pin(path) for path in (args.hl, args.oracle, pathlib.Path(__file__),
            ROOT / "scripts/bootstrap-parse-oracle.rs", ROOT / "scripts/bootstrap-front.py",
            ROOT / "src/syntax/mod.rs", ROOT / "src/syntax/parser.rs", ROOT / "src/syntax/lexer.rs",
            ROOT / "src/syntax/ast.rs", ROOT / "src/effect.rs", *programs.values())]
    if args.host is not None:
        pins.extend(FRONT.pin(path) for path in (args.host, *modules.values()))
    FRONT.write_json(args.out / "manifest.json", {"scope": "expression/type fragments: HL lexer -> HL parser arena against actual Rust AST",
        "whole_program_parsing": False, "fixture_count": len(cases),
        "selected_source_fragment_count": sum("origin" in case for case in cases),
        "fixture_counts_by_component": {key: sum(case["component"] == key for case in cases)
                                        for key in ("expr", "type")},
        "native_executed": args.host is not None, "pins": pins, "fixtures": cases,
        "source_bytes_max": SOURCE_BYTES_MAX, "nesting_depth_max": DEPTH_MAX,
        "process_seconds_max": args.seconds_max, "subset": bool(args.case)})
    results = []
    for index, case in enumerate(cases):
        try:
            result = compare(args, case, args.out / "cases" / str(index), programs, modules)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
            result = {"name": case["name"], "passed": False, "failure": str(error)}
        results.append(result)
    failures = [value for value in results if not value["passed"]]
    mutations = []
    if not failures and not args.case:
        for index, mutation in enumerate(source_mutations()):
            if args.component in ("all", mutation["component"]):
                mutations.append(mutation_compare(args, mutation, index, programs, modules))
    FRONT.write_json(args.out / "summary.json", {"cases": len(results), "passed": len(results) - len(failures),
        "failures": failures, "source_mutations": mutations, "native_executed": args.host is not None,
        "source_mutations_executed": bool(mutations), "subset": bool(args.case)})
    print(f"bootstrap-parse: {len(results) - len(failures)}/{len(results)} actual Rust AST matches; "
          f"native {'executed' if args.host else 'NOT executed'}; {len(mutations)} source mutations")
    return 1 if failures or any(not value["passed"] for value in mutations) else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"bootstrap-parse: {error}", file=sys.stderr)
        sys.exit(1)
