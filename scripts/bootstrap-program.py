import argparse
import importlib.util
import json
import pathlib
import struct
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("bootstrap_front", ROOT / "scripts/bootstrap-front.py")
FRONT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(FRONT)
SOURCE_BYTES_MAX = FRONT.SOURCE_BYTES_MAX
DEPTH_MAX = 64
EVENT_BYTES = 12
OUTPUT_BYTES_MAX = 134218752
RESOURCE_FIXTURE_BYTES_MAX = SOURCE_BYTES_MAX + 1
RESOURCE_CAP_OFFSETS = (-1, 0, 1)
RESOURCE_CODE_NAME_BYTES = 65500
RESOURCE_CODE_FIELDS = 16380
RESOURCE_CODE_WITNESS_BYTES = 131039
ABSENT = 4294967295
ITEM_KINDS = set(range(11, 26))
STATEMENT_KINDS = set(range(101, 119)) - {116}
NESTED_KINDS = {1, 10, *range(26, 32), *range(119, 133)}


def wrapped(body):
    return "harness sample\nfn run() {\n" + body + "\n}\n"


def climb(rule="mean by margin", extra=""):
    return ("climb improve over state_value " + extra +
            " ledger log cycles cycles_max trials trials_max metric quality higher at most score_max "
            "accept " + rule + " { propose(old) { yield candidate(old, \"hypothesis\") } "
            "measure(candidate_value) { yield score(1) yield cost 1 } }")


def item_fixtures():
    items = {
        "empty": "", "const": "const limit: u64 = 18446744073709551615",
        "type-variants": "type result = ok(text, u64) | failed(text) | empty",
        "type-values": 'type mode = "fast" | "slow"',
        "tool-minimal": "tool fetch() -> text effect none",
        "tool-full": "tool fetch(x: text, y: u64 = 2) -> text or blob<size_max> effect external "
                     "recoverable interruptible by wake, cancel jobs at most jobs_max finds available paid by funds",
        "code": "code execute { tools fetch, read steps steps_max interruptible by wake "
                "interruptible by cancel bytes bytes_max }",
        "wallet": "wallet funds spend at most spend_max charge at most charge_max payments at most payments_max",
        "listing": "tools from listing(available, tools_max)(x: text = \"value\") effect idempotent paid by funds",
        "model": "model infer calls calls_max reply response window window_max modes fast, slow "
                 "settings(temperature: u64 = 1, seed: u64) interruptible by wake wire anthropic",
        "model-minimal": "model infer calls calls_max", "state": "state { count: u64 values: list<text, limit> }",
        "invariant": "invariant bounded: count <= limit", "function": "fn identity(x: text) -> text { return x }",
        "function-no-result": "fn noop() {}", "handler": "on run(x: text) -> text requires true { return x }",
        "event-bare": "on wake", "event": "on wake(x: u64) bound events_max",
        "spawn": 'spawn child runs run from "child.hl" sessions at most sessions_max',
        "spawn-minimal": 'spawn child runs run from "child.hl"', "fork": "fork copy at latest",
        "side": "on side background() -> text { return \"done\" }",
        "idle": "on idle tick() at due bound turns_max -> text { return \"done\" }",
        "session-end": "on session end() -> text { return \"done\" }",
        "real-session-end": "fn session_end() {} on session end() -> text { return \"done\" }",
        "forked-handler": "on forked() -> text { return \"done\" }",
    }
    hooks = ("before tool()", "after tool()", "on session start", "on prompt submit()",
             "on pre compact", "on post compact()", "on stop", "on subagent start",
             "on subagent stop()", "on forked()")
    for index, hook in enumerate(hooks):
        items[f"hook-{index}"] = hook + " {}"
    return [{"name": "item/" + name, "source": "harness sample\n" + source, "accepted": True}
            for name, source in sorted(items.items())]


def statement_fixtures():
    statements = {
        "let": "let x: u64 = 1 let y = x + 2", "assign": "x = x + 1",
        "var": "var x: u64 = 1 var y = []", "set-index": "set values[0 + 1] = 2",
        "push": "push values 1", "clear": "clear values",
        "keep": "keep values last 2 after start", "keep-no-first": "keep values last 2",
        "rewrite": 'rewrite values { value(x) => x, empty => drop, "text" => \"new\" }',
        "keep-blobs": "keep values blobs last count_max",
        "if": "if true { return 1 } else if false {} else { return 2 }",
        "match": 'match value { ok(x) => { return x }, "no" => {}, empty => {} }',
        "loop": "loop step below steps_max while true { push values step }",
        "loop-no-guard": "loop step below steps_max {}",
        "for": "for x in values parallel { call(x) } for x in values {}",
        "return": "return infer(context) mode fast with { temperature: 1 }",
        "call": "call(1, other(2)) wait(1)",
        "soft-keyword-calls": "var() set() rewrite() climb() yield()",
        "climb": climb(), "climb-sign": climb("sign at least wins_min"),
        "climb-best": climb("best by margin"),
        "climb-when": climb("when(before_value, after_value) after_value > before_value"),
        "climb-full": climb("mean by margin", "from old end done candidates candidates_max "
                            "cost cost_max propose propose_cost trial trial_cost wall wall_max failures failures_max "
                            "metric loss lower at most loss_max within tolerance gate true"),
        "yield-score-empty": "yield score()", "yield-candidate": 'yield candidate(1, "why")',
        "yield-cost": "yield cost 1",
    }
    return [{"name": "statement/" + name, "source": wrapped(source), "accepted": True}
            for name, source in sorted(statements.items())]


def invalid_fixtures():
    items = {
        "empty": "", "header": "harness", "header-keyword": "harness return",
        "unknown-item": "harness sample unknown", "const-no-number": "harness sample const n: u64 = value",
        "variant-empty": "harness sample type result = ok()", "type-value-mixed": 'harness sample type mode = "x" | name',
        "numeric-bound": "harness sample model infer calls 2", "bad-effect": "harness sample tool f() -> text effect hidden",
        "tool-no-close": "harness sample tool f(x: text -> text effect none",
        "code-open": "harness sample code named {", "code-dynamic-name": "harness sample code named { limit 2 }",
        "event-no-bound": "harness sample on wake()", "function-open": "harness sample fn f() {",
        "session-end-no-params": "harness sample on session end {}",
        "spawn-file": "harness sample spawn child runs run from filename",
    }
    statements = {
        "let-no-value": "let x =", "set-no-index": "set values[] = 1", "keyword-statement": "else",
        "unknown-statement": "unknown", "if-open": "if true {", "match-pattern-empty": "match x { ok() => {} }",
        "match-no-arrow": "match x { ok(x) {} }", "rewrite-no-entry": "rewrite values { ok => }",
        "loop-numeric-bound": "loop named below 2 {}", "yield-unknown": "yield unknown 1",
        "yield-one-candidate": "yield candidate(1)", "yield-three-candidates": "yield candidate(1, 2, 3)",
        "climb-missing": "climb improve over x { propose(p) {} measure(m) {} }",
        "climb-repeat": climb(extra="cycles duplicate"),
        "climb-bad-metric": climb(extra="metric loss sideways at most limit"),
        "climb-bad-rule": climb("unknown"),
        "take-keyword": "return take return", "field-number": "return value.0",
        "wait-number": "return wait(1) at most 2", "mode-keyword": "return infer() mode return",
        "setting-keyword": "return infer() with { return: 1 }",
        "blob-bound": "let x: blob<2> = value", "bytes-keyword": "let x: bytes<return> = value",
    }
    cases = [{"name": "invalid/" + name, "source": source, "accepted": False}
             for name, source in sorted(items.items())]
    cases.extend({"name": "invalid-statement/" + name, "source": wrapped(source), "accepted": False}
                 for name, source in sorted(statements.items()))
    cases.extend({"name": "lexical/" + name, "source": source, "status": "lex_error"}
                 for name, source in (("unicode", "harness é"), ("overflow", "harness h const n: u64 = 18446744073709551616"),
                                      ("text", 'harness h type t = "unclosed'), ("escape", 'harness h type t = "\\t"')))
    return cases


def depth_fixtures():
    cases = []
    for count in (DEPTH_MAX - 2, DEPTH_MAX - 1, DEPTH_MAX, DEPTH_MAX + 1):
        shapes = {
            "blocks": wrapped("loop x below cap {" * count + "}" * count),
            "if": wrapped("if true {" * count + "}" * count),
            "else-if": wrapped("if true {} " + "else if true {} " * count),
            "expr-in-block": wrapped("return " + "(" * count + "x" + ")" * count),
            "type-in-state": "harness h state { x: " + "known<" * count + "u64" + ">" * count + " }",
        }
        for name, source in sorted(shapes.items()):
            cases.append({"name": f"depth/{name}-{count}", "source": source})
    return cases


def resource_pad(source, source_bytes):
    remaining = source_bytes - len(source.encode("utf8"))
    if remaining < 0 or source_bytes > RESOURCE_FIXTURE_BYTES_MAX:
        raise ValueError("resource fixture exceeds its named source bound")
    return source + " " * remaining


def resource_fixtures():
    witness = "harness h code " + "x" * RESOURCE_CODE_NAME_BYTES + " { " + "a b " * RESOURCE_CODE_FIELDS + "}"
    if len(witness.encode("utf8")) != RESOURCE_CODE_WITNESS_BYTES:
        raise ValueError("code-field diagnostic witness size changed")
    cases = [{"name": "resource/code-field-diagnostic-witness", "source": witness, "accepted": True},
             {"name": "resource/code-key-keyword-error", "source": "harness h code named { return limit }", "accepted": False},
             {"name": "resource/code-key-number-error", "source": "harness h code named { 1 limit }", "accepted": False},
             {"name": "resource/code-bound-number-error", "source": "harness h code named { key 2 }", "accepted": False},
             {"name": "resource/code-bound-keyword-error", "source": "harness h code named { key return }", "accepted": False}]
    prefix, suffix = 'harness h type literal = "', '"'
    for shape, character in (("ascii", "x"), ("utf8", "é")):
        width = len(character.encode("utf8"))
        for offset in RESOURCE_CAP_OFFSETS:
            size = SOURCE_BYTES_MAX + offset
            payload_bytes = size - len((prefix + suffix).encode("utf8"))
            source = prefix + character * (payload_bytes // width) + "x" * (payload_bytes % width) + suffix
            case = {"name": f"resource/nearcap-{shape}-{size}", "source": source}
            if size > SOURCE_BYTES_MAX:
                case["status"] = "bound"
            else:
                case["accepted"] = True
            cases.append(case)
    code_prefix, code_suffix, field = "harness h code c { ", "}", "a b "
    fields_max = (SOURCE_BYTES_MAX - len(code_prefix + code_suffix)) // len(field)
    code = resource_pad(code_prefix + field * fields_max + code_suffix, SOURCE_BYTES_MAX)
    cases.append({"name": "resource/token-dense-code-fields", "source": code, "accepted": True})
    values_prefix, value = 'harness h type t = "x"', ' | "x"'
    values_max = (SOURCE_BYTES_MAX - len(values_prefix)) // len(value)
    values = resource_pad(values_prefix + value * values_max, SOURCE_BYTES_MAX)
    cases.append({"name": "resource/literal-dense-type-values", "source": values, "accepted": True})
    for count in (DEPTH_MAX - 2, DEPTH_MAX - 1, DEPTH_MAX, DEPTH_MAX + 1):
        source = wrapped("if true {" * count + "return 1" + "}" * count)
        cases.append({"name": f"resource/depth-dense-{count}",
                      "source": resource_pad(source, SOURCE_BYTES_MAX)})
    for case in cases:
        if len(case["source"].encode("utf8")) > RESOURCE_FIXTURE_BYTES_MAX:
            raise ValueError("resource fixture exceeds resource source bound")
    return cases


def arguments():
    parser = argparse.ArgumentParser(description=(
        "Compare actual HL lexer -> composed HL whole-program grammar with actual Rust AST events. "
        "Default scope includes every tracked .hl, even expected-invalid sources; no exclusions at the source cap. "
        "No builds, timings, paid requests or external jobs. --case explicitly selects a nonacceptance subset."))
    for field in ("hl", "oracle", "program", "composition", "out"):
        parser.add_argument("--" + field, required=True, type=pathlib.Path)
    parser.add_argument("--lexer-program", type=pathlib.Path, default=ROOT / "compiler/front/lex.hl")
    parser.add_argument("--host", type=pathlib.Path)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--resource", action="store_true",
                        help="run only finite near-cap fixtures; --case can select explicit resource or baseline cases")
    parser.add_argument("--seconds-max", type=int, default=FRONT.PROCESS_SECONDS_MAX)
    args = parser.parse_args()
    if args.seconds_max < 1:
        parser.error("--seconds-max must be a positive caller bound")
    for field in ("hl", "oracle", "program", "composition", "out", "lexer_program", "host"):
        value = getattr(args, field)
        if value is not None:
            setattr(args, field, value.resolve())
    return args


def inventory():
    result = subprocess.run(["git", "ls-files", "-z", "--", "*.hl"], cwd=ROOT,
                            capture_output=True, check=True, timeout=FRONT.PROCESS_SECONDS_MAX)
    cases = []
    for encoded in sorted(filter(None, result.stdout.split(b"\x00"))):
        relative = encoded.decode("utf8")
        data = (ROOT / relative).read_bytes()
        data.decode("utf8")
        cases.append({"name": "tracked/" + relative, "source": data.decode("utf8"),
                      "origin": {"path": relative, "source_bytes": len(data), "sha256": FRONT.digest(data)}})
    if not cases:
        raise ValueError("tracked .hl inventory is empty")
    return cases


def run(args, directory, name, command):
    return FRONT.command(command, directory, name, args.seconds_max)


def interpret(args, directory, name, program, handler, source):
    run(args, directory, name, [args.hl, "run", program, "--handler", handler, "--arg-file", source])
    target = directory / (name + ".result")
    target.write_bytes(FRONT.finished(directory / (name + ".stdout")))
    return target


def native(args, directory, name, module, source):
    target = directory / (name + ".result")
    run(args, directory, name, [args.host, "run", "--module", module,
        "--journal", directory / (name + ".journal"), "--cwd", directory, "--handler", "compile",
        "--args", json.dumps({"input_path": str(source), "output_path": str(target)})])
    if not target.is_file():
        raise ValueError(f"native handler did not write {target}")
    return target


def prepare(args, programs):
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


def lexical_category(message):
    exact = {"number does not fit in u64": 1, "a hex number needs a digit after 0x": 2,
             "a number is followed by a letter": 3,
             "a byte literal holds one ascii character, such as 'a'": 5,
             "byte literal is not closed with '": 6,
             "text literal is not closed before the end of the file": 7,
             "text literal is not closed before the end of its line": 8}
    if message in exact:
        return exact[message]
    for prefix, category in (("unknown escape in byte literal:", 4),
                             ("unknown escape in text literal:", 9), ("unexpected character ", 10)):
        if message.startswith(prefix):
            return category
    raise ValueError("unmapped actual Rust lexer diagnostic: " + message)


def protocol(data):
    if data == b"bound source_bytes_max":
        return {"status": "bound"}
    parts = data.decode("ascii").split(" ")
    if len(parts) == 4 and parts[0] in ("error", "lex_error"):
        if not parts[1].isdecimal() or not parts[2].isdecimal():
            raise ValueError("invalid positioned diagnostic")
        line, column = map(int, parts[1:3])
        message = bytes.fromhex(parts[3])
        if line < 1 or column < 1 or not message or message.hex() != parts[3]:
            raise ValueError("noncanonical diagnostic")
        return {"status": parts[0], "line": line, "column": column, "message": message.decode("utf8")}
    if len(parts) != 2 or parts[0] != "ok":
        raise ValueError("invalid whole-program oracle protocol")
    raw = bytes.fromhex(parts[1])
    if raw.hex() != parts[1] or len(raw) > OUTPUT_BYTES_MAX:
        raise ValueError("noncanonical or oversized AST event stream")
    return {"status": "ok", "event_bytes": len(raw), "raw": raw}


def event_kinds(raw, tokens):
    cursor = 0
    stack = []
    kinds = set()
    event_count_max = len(raw) // EVENT_BYTES
    for _ in range(event_count_max):
        if cursor == len(raw):
            break
        if len(raw) - cursor < EVENT_BYTES:
            raise ValueError("truncated event header")
        tag, a, b = struct.unpack_from("<III", raw, cursor)
        cursor += EVENT_BYTES
        if tag == 1:
            if a not in ITEM_KINDS | STATEMENT_KINDS | NESTED_KINDS or b != ABSENT and b >= tokens:
                raise ValueError("invalid AST kind or at-position")
            kinds.add(a)
            stack.append((tag, a))
        elif tag == 2:
            if b != 0 or not stack or stack.pop() != (1, a):
                raise ValueError("unbalanced AST node")
        elif tag == 3:
            if a >= tokens or b not in (0, 1):
                raise ValueError("invalid name token reference")
        elif tag == 4:
            if a not in (0, 1) or b != 0:
                raise ValueError("invalid option flag")
        elif tag == 5:
            if a != 0 or b != 0:
                raise ValueError("invalid vector header")
            stack.append((5, 0))
        elif tag == 6:
            if a != 0 or b != 0 or not stack or stack.pop() != (5, 0):
                raise ValueError("unbalanced vector")
        elif tag == 7:
            if b != 0:
                raise ValueError("invalid scalar reserved word")
        elif tag in (8, 9):
            if b != 0 or a > len(raw) - cursor:
                raise ValueError("truncated or invalid embedded arena")
            cursor += a
        else:
            raise ValueError("unknown AST event tag")
    if cursor != len(raw) or stack:
        raise ValueError("incomplete AST event stream")
    if not raw.startswith(struct.pack("<III", 1, 1, ABSENT)):
        raise ValueError("AST does not start with Program")
    return sorted(kinds)


def lexical_expectation(expected):
    if expected["status"] != "lex_error":
        raise ValueError("lexer rejected input accepted lexically by actual Rust")
    category = lexical_category(expected["message"])
    return f"error {expected['line']} {expected['column']} {category}".encode("ascii")


def compare_source_bound(args, directory, source, modules, expected_bytes, expected_tokens, token_bytes, result):
    marker = b"bound source_bytes_max"
    if len(source.read_bytes()) <= SOURCE_BYTES_MAX:
        raise ValueError("actual Rust oracle returned source bound within source policy")
    if expected_bytes != marker or expected_tokens != marker:
        raise ValueError("actual Rust oracle source bounds disagree")
    result["source_bound"] = "source_bytes_max"
    result["parser_executed"] = False
    result["native_parser_executed"] = False
    result["interpreter_match"] = token_bytes == marker
    if args.host is not None:
        actual = native(args, directory, "lexer-native", modules["lexer"], source)
        result["native_lexer_match"] = actual.read_bytes() == marker
    result["passed"] = result["interpreter_match"] and result.get("native_lexer_match", True)
    FRONT.write_json(directory / "result.json", result)
    return result


def compare(args, case, directory, programs, modules):
    source = directory / "source.hl"
    expected_bytes = run(args, directory, "oracle", [args.oracle, source])
    expected = protocol(expected_bytes)
    expected_tokens = run(args, directory, "oracle-tokens", [args.oracle, "tokens", source])
    accepted = case.get("accepted")
    if accepted is not None and accepted != (expected["status"] == "ok"):
        raise ValueError(f"fixture disagrees with actual Rust parser: {case['name']}: {expected_bytes!r}")
    if "status" in case and case["status"] != expected["status"]:
        raise ValueError(f"fixture oracle status differs: {case['name']}")
    token_path = interpret(args, directory, "lexer", programs["lexer"], "tokenize", source)
    token_bytes = token_path.read_bytes()
    lexical = FRONT.protocol(token_bytes, len(source.read_bytes()))
    if lexical["status"] == "ok" and token_bytes != expected_tokens:
        raise ValueError("HL lexer canonical tokens differ from actual Rust lexer")
    if lexical["status"] != "ok" and expected_tokens != expected_bytes:
        raise ValueError("actual Rust lexer/program lexical diagnostics disagree")
    result = {"name": case["name"], "oracle_status": expected["status"], "kinds": [],
              "native_executed": args.host is not None}
    if expected["status"] == "bound":
        return compare_source_bound(args, directory, source, modules, expected_bytes, expected_tokens, token_bytes, result)
    result["parser_executed"] = lexical["status"] == "ok"
    result["native_parser_executed"] = args.host is not None and result["parser_executed"]
    if lexical["status"] == "ok":
        if expected["status"] == "lex_error":
            raise ValueError("HL lexer accepted a Rust lexical error")
        if expected["status"] == "ok":
            result["kinds"] = event_kinds(expected["raw"], lexical["tokens"])
        actual = interpret(args, directory, "parser", programs["parser"], "parse", token_path)
        protocol(actual.read_bytes())
        result["interpreter_match"] = actual.read_bytes() == expected_bytes
    else:
        result["interpreter_match"] = token_bytes == lexical_expectation(expected)
    if args.host is not None:
        native_tokens = native(args, directory, "lexer-native", modules["lexer"], source)
        result["native_lexer_match"] = native_tokens.read_bytes() == token_bytes
        if lexical["status"] == "ok":
            actual = native(args, directory, "parser-native", modules["parser"], native_tokens)
            protocol(actual.read_bytes())
            result["native_parser_match"] = actual.read_bytes() == expected_bytes
        else:
            result["native_parser_match"] = False
            result["native_lexical_match"] = native_tokens.read_bytes() == lexical_expectation(expected)
    keys = ["interpreter_match", "native_lexer_match"]
    keys.append("native_parser_match" if lexical["status"] == "ok" else "native_lexical_match")
    result["passed"] = all(result.get(key, True) for key in keys)
    FRONT.write_json(directory / "result.json", result)
    return result


def source_mutations():
    return (
        {"name": "program-kind", "before": "push out pg_begin(1, pg_absent)",
         "after": "push out pg_begin(10, pg_absent)", "source": "harness sample"},
        {"name": "constant-type", "before": "let chunk = pg_begin(11, pg_absent)",
         "after": "let chunk = pg_begin(12, pg_absent)", "source": "harness sample const n: u64 = 1"},
        {"name": "state-position", "before": "let chunk = pg_begin(18, start)",
         "after": "let chunk = pg_begin(18, pg_absent)", "source": "harness sample state {}"},
        {"name": "return-kind", "before": "push out pg_begin(114, cursor)",
         "after": "push out pg_begin(115, cursor)", "source": wrapped("return 1")},
    )


def mutation_compare(args, mutation, index, programs, modules):
    directory = args.out / "mutations" / str(index)
    directory.mkdir(parents=True)
    original = programs["parser"].read_text()
    if original.count(mutation["before"]) != 1:
        raise ValueError(f"mutation anchor absent or ambiguous: {mutation['name']}")
    program = directory / "mutated.hl"
    program.write_text(original.replace(mutation["before"], mutation["after"]))
    run(args, directory, "check", [args.hl, "check", program])
    changed_programs = dict(programs, parser=program)
    changed_modules = dict(modules)
    if args.host is not None:
        module = directory / "mutated.wasm"
        module.write_bytes(run(args, directory, "emit", [args.hl, "emit", "--format", "wasm",
                           "--target", "native-jsonl", program]))
        changed_modules["parser"] = module
    pipeline = directory / "pipeline"
    pipeline.mkdir()
    (pipeline / "source.hl").write_text(mutation["source"])
    comparison = compare(args, dict(mutation, accepted=True), pipeline, changed_programs, changed_modules)
    result = {"name": mutation["name"], "interpreter_caught": not comparison["interpreter_match"],
              "native_executed": args.host is not None}
    if args.host is not None:
        result["native_caught"] = comparison["native_lexer_match"] and not comparison["native_parser_match"]
    result["passed"] = result["interpreter_caught"] and result.get("native_caught", True)
    FRONT.write_json(directory / "result.json", result)
    return result


def composition_pin(value, expected, absolute):
    if not isinstance(value, dict) or set(value) != {"path", "bytes", "sha256"}:
        raise ValueError("invalid composition pin fields")
    if not isinstance(value["path"], str):
        raise ValueError("invalid composition pin path")
    path = pathlib.Path(value["path"])
    if path.is_absolute() != absolute:
        raise ValueError("composition pin path has wrong scope: " + str(path))
    resolved = path.resolve() if absolute else (ROOT / path).resolve()
    if resolved != expected.resolve():
        raise ValueError("composition pin names wrong input: " + str(path))
    canonical = str(resolved) if absolute else str(resolved.relative_to(ROOT))
    if value["path"] != canonical:
        raise ValueError("composition pin path is not canonical: " + str(path))
    data = resolved.read_bytes()
    if type(value["bytes"]) is not int or value["bytes"] != len(data):
        raise ValueError("composition byte count differs: " + str(path))
    if value["sha256"] != FRONT.digest(data):
        raise ValueError("composition digest differs: " + str(path))
    return {"path": str(resolved), "sha256": value["sha256"]}


def composition_inputs(values, expected, absolute):
    if not isinstance(values, list) or len(values) != len(expected):
        raise ValueError("composition input inventory differs")
    pins = []
    remaining = {str(path.resolve()) for path in expected}
    for value in values:
        if not isinstance(value, dict) or not isinstance(value.get("path"), str):
            raise ValueError("invalid composition input pin")
        path = pathlib.Path(value["path"])
        resolved = path.resolve() if absolute else (ROOT / path).resolve()
        if str(resolved) not in remaining:
            raise ValueError("unexpected or duplicate composition input: " + str(path))
        pins.append(composition_pin(value, resolved, absolute))
        remaining.remove(str(resolved))
    if remaining:
        raise ValueError("composition inputs missing")
    return pins


def composition(args):
    raw = args.composition.read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("kind") != "source composition, no parser execution":
        raise ValueError("invalid composition manifest kind")
    if value.get("reused_expression_type_grammar_changes") is not False:
        raise ValueError("composition did not preserve proven expression/type grammar")
    required = [ROOT / "scripts/bootstrap-program-build.py"]
    required.extend(ROOT / "compiler/front" / name for name in
                    ("parse-expr.hl", "parse-type.hl", "parse-common.hl", "parse-stmt.hl", "parse-program.hl"))
    pins = composition_inputs(value.get("inputs"), required, False)
    pins.append(composition_pin(value.get("output"), args.program, True))
    oracle = value.get("oracle_build")
    if not isinstance(oracle, dict) or type(oracle.get("returncode")) is not int or oracle["returncode"] != 0:
        raise ValueError("composition lacks a successful pinned oracle build")
    required_oracle = [ROOT / name for name in ("scripts/bootstrap-program-oracle.rs", "src/effect.rs",
                       "src/syntax/mod.rs", "src/syntax/ast.rs", "src/syntax/lexer.rs", "src/syntax/parser.rs")]
    pins.extend(composition_inputs(oracle.get("inputs"), required_oracle, True))
    pins.append(composition_pin(oracle.get("executable"), args.oracle, True))
    command = ["rustc", "--edition=2024", "-O", str(required_oracle[0]), "-o", str(args.oracle)]
    if oracle.get("command") != command:
        raise ValueError("composition oracle build command differs")
    manifest_pin = {"path": str(args.composition), "sha256": FRONT.digest(raw)}
    pins.append(manifest_pin)
    return raw, manifest_pin, pins


def pinned_inputs(args, programs):
    paths = [args.hl, args.oracle, pathlib.Path(__file__),
             ROOT / "scripts/bootstrap-program-oracle.rs", ROOT / "scripts/bootstrap-parse-oracle.rs",
             ROOT / "scripts/bootstrap-front.py", ROOT / "scripts/bootstrap-program-build.py",
             ROOT / "scripts/bootstrap-program.sh", ROOT / "src/syntax/mod.rs",
             ROOT / "src/syntax/parser.rs", ROOT / "src/syntax/lexer.rs",
             ROOT / "src/syntax/ast.rs", ROOT / "src/effect.rs", *programs.values()]
    paths.extend(sorted((ROOT / "compiler/front").glob("*.hl")))
    if args.host is not None:
        paths.append(args.host)
    return [FRONT.pin(path) for path in sorted(set(paths))]


def preserve_cases(args, cases):
    inputs = []
    for index, case in enumerate(cases):
        directory = args.out / "cases" / str(index)
        directory.mkdir(parents=True)
        source = directory / "source.hl"
        source.write_bytes(case["source"].encode("utf8"))
        metadata = {key: value for key, value in case.items() if key != "source"}
        metadata["input"] = FRONT.pin(source)
        metadata["source_bytes"] = source.stat().st_size
        FRONT.write_json(directory / "input.json", metadata)
        inputs.append(metadata)
    return inputs


def verify_pins(pins):
    for pin in pins:
        if FRONT.pin(pathlib.Path(pin["path"])) != pin:
            raise ValueError("pinned input changed during run: " + pin["path"])


def execute_cases(args, cases, programs, modules):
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


def coverage(results, subset):
    observed = set().union(*(set(result.get("kinds", [])) for result in results))
    required = ITEM_KINDS | STATEMENT_KINDS | NESTED_KINDS
    missing = sorted(required - observed)
    return {"observed": sorted(observed), "missing": missing,
            "complete": not missing, "required_for_acceptance": not subset}


def main():
    args = arguments()
    composition_raw, composition_manifest, composition_pins = composition(args)
    if args.out.exists() and any(args.out.iterdir()):
        raise ValueError("output directory must be empty; preserve earlier evidence")
    args.out.mkdir(parents=True, exist_ok=True)
    composition_copy = args.out / "composition.json"
    composition_copy.write_bytes(composition_raw)
    composition_copy_pin = FRONT.pin(composition_copy)
    tracked = inventory()
    tracked_pins = [case["origin"] for case in tracked]
    resource_cases = resource_fixtures() if args.resource else []
    available = item_fixtures() + statement_fixtures() + invalid_fixtures() + depth_fixtures() + tracked + resource_cases
    cases = resource_cases if args.resource else available
    if len({case["name"] for case in available}) != len(available):
        raise ValueError("case names are not unique")
    if args.case:
        wanted = set(args.case)
        absent = wanted - {case["name"] for case in available}
        if absent:
            raise ValueError(f"unknown cases: {sorted(absent)}")
        cases = [case for case in available if case["name"] in wanted]
    programs = {"lexer": args.lexer_program, "parser": args.program}
    pins = pinned_inputs(args, programs) + composition_pins + [composition_copy_pin]
    inputs = preserve_cases(args, cases)
    oversized = [pin for pin in tracked_pins if pin["source_bytes"] > SOURCE_BYTES_MAX]
    manifest = {"scope": "HL lexer -> whole-program AST events vs actual syntax::parse",
                "whole_program_parsing": True, "compiler_bootstrap_equivalence": False,
                "composition": composition_manifest, "composition_copy": composition_copy_pin,
                "profile": "resource" if args.resource else "default",
                "acceptance_scope": not (args.resource or args.case),
                "resource_profile": {"enabled": args.resource, "fixture_bytes_max": RESOURCE_FIXTURE_BYTES_MAX,
                                     "fixture_count": len(resource_cases),
                                     "fixture_names": [case["name"] for case in resource_cases],
                                     "code_field_witness_bytes": RESOURCE_CODE_WITNESS_BYTES},
                "subset": bool(args.case), "tracked_inventory": tracked_pins,
                "tracked_sources_selected": sum("origin" in case for case in cases),
                "excluded_tracked_sources": [], "oversized_tracked_sources": oversized,
                "source_bytes_max": SOURCE_BYTES_MAX, "nesting_depth_max": DEPTH_MAX,
                "output_bytes_max": OUTPUT_BYTES_MAX, "pins": pins, "inputs": inputs,
                "process_seconds_max": args.seconds_max, "native_executed": args.host is not None,
                "source_mutations": list(source_mutations())}
    manifest_path = args.out / "manifest.json"
    FRONT.write_json(manifest_path, manifest)
    manifest_pin = FRONT.pin(manifest_path)
    if oversized:
        raise ValueError("tracked .hl exceeds source_bytes_max; inventory pinned, no exclusions allowed")
    modules = prepare(args, programs)
    module_pins = [FRONT.pin(path) for path in modules.values()]
    module_manifest = args.out / "modules.json"
    FRONT.write_json(module_manifest, module_pins)
    module_manifest_pin = FRONT.pin(module_manifest)
    results = execute_cases(args, cases, programs, modules)
    failures = [result for result in results if not result["passed"]]
    nonacceptance = bool(args.case) or args.resource
    observed = coverage(results, nonacceptance)
    mutations = []
    if not failures and not nonacceptance:
        for index, mutation in enumerate(source_mutations()):
            mutations.append(mutation_compare(args, mutation, index, programs, modules))
    verify_pins(pins + module_pins + [manifest_pin, module_manifest_pin] + [entry["input"] for entry in inputs])
    if [case["origin"] for case in inventory()] != tracked_pins:
        raise ValueError("tracked .hl inventory changed during run")
    passed = not failures and all(value["passed"] for value in mutations)
    if not nonacceptance:
        passed = passed and observed["complete"] and len(mutations) == len(source_mutations())
    summary = {"cases": len(results), "passed": len(results) - len(failures), "failures": failures,
               "coverage": observed, "source_mutations": mutations, "subset": bool(args.case),
               "native_executed": args.host is not None, "manifest": manifest_pin,
               "parser_cases": sum(result.get("parser_executed", False) for result in results),
               "native_parser_cases": sum(result.get("native_parser_executed", False) for result in results),
               "module_pins": module_pins, "module_manifest": module_manifest_pin,
               "oracle_status_counts": {status: sum(value.get("oracle_status") == status for value in results)
                                        for status in ("ok", "error", "lex_error", "bound")},
               "acceptance_scope": not nonacceptance, "resource_profile_complete": args.resource and not args.case and passed,
               "profile": "resource" if args.resource else "default",
               "success": passed}
    FRONT.write_json(args.out / "summary.json", summary)
    print(f"bootstrap-program: {summary['passed']}/{len(results)} exact pipeline comparisons; "
          f"native {'executed' if args.host else 'NOT executed'}; {len(mutations)} source mutants")
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"bootstrap-program: {error}", file=sys.stderr)
        sys.exit(1)
