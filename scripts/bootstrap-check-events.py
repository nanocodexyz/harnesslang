import ast
import importlib.util
import pathlib
import struct
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
GLOBALS_PATH = ROOT / "scripts/bootstrap-check-globals.py"
GLOBALS_RAW = GLOBALS_PATH.read_bytes()
spec = importlib.util.spec_from_file_location("events_runner_globals", GLOBALS_PATH)
GLOBALS = importlib.util.module_from_spec(spec)
exec(compile(GLOBALS_RAW, str(GLOBALS_PATH), "exec"), GLOBALS.__dict__)
BASE, PROGRAM, FRONT = GLOBALS.BASE, GLOBALS.PROGRAM, GLOBALS.FRONT
ORACLE_PATH = ROOT / "scripts/bootstrap-check-events-oracle.py"
FIXTURES_PATH = ROOT / "scripts/bootstrap-check-events-fixtures.py"
ORACLE_RAW, FIXTURES_RAW = ORACLE_PATH.read_bytes(), FIXTURES_PATH.read_bytes()
ORACLE_SPEC = importlib.util.spec_from_file_location("events_runner_oracle", ORACLE_PATH)
ORACLE = importlib.util.module_from_spec(ORACLE_SPEC)
exec(compile(ORACLE_RAW, str(ORACLE_PATH), "exec"), ORACLE.__dict__)
FIXTURES_SPEC = importlib.util.spec_from_file_location("events_runner_fixtures", FIXTURES_PATH)
FIXTURES = importlib.util.module_from_spec(FIXTURES_SPEC)
exec(compile(FIXTURES_RAW, str(FIXTURES_PATH), "exec"), FIXTURES.__dict__)
ABSENT, TOKENS_MAX, OUTPUT_BYTES_MAX = GLOBALS.ABSENT, GLOBALS.TOKENS_MAX, GLOBALS.OUTPUT_BYTES_MAX
BOUNDARY = "Any Spawn: unchanged tools-only frontier. Zero Spawn: ordered metadata through wallet/state/events/interrupts, stopping before functions and all later validation. No accepted IR. Climb unsupported."


def fixtures():
    cases = [dict(case) for case in GLOBALS.fixtures()]
    changed = set()
    for case in cases:
        if case["name"] in FIXTURES.PHASE_CHANGES:
            before, after, reason = FIXTURES.PHASE_CHANGES[case["name"]]
            if case["phase"] != before:
                raise ValueError("reviewed inherited phase changed: " + case["name"])
            case.update(phase=after, previous_globals_phase=before, expected_phase_basis=reason + "; prediction only, UNEXECUTED")
            changed.add(case["name"])
    if changed != set(FIXTURES.PHASE_CHANGES):
        raise ValueError("unused inherited phase change")
    return cases + FIXTURES.fixtures()


def projection(raw):
    if raw[:4] == b"DCL3":
        return dict(GLOBALS.projection(raw), context_continuation=False, accepted_IR=False)
    if len(raw) < 28 or raw[:4] != b"DCL5":
        raise ValueError("missing ordered events prefix header")
    version, *lengths = struct.unpack_from("<6I", raw, 4)
    if version != 5 or any(size > OUTPUT_BYTES_MAX for size in lengths) or len(raw) != 28 + sum(lengths):
        raise ValueError("invalid events version/byte lengths")
    sections, at = [], 28
    for size in lengths:
        sections.append(raw[at:at + size])
        at += size
    base_raw, wallet_raw, state_raw, events_raw, frontier_raw = sections
    base = GLOBALS.projection(base_raw)
    if not base["guarded_continuation"]:
        raise ValueError("new prefix crossed nonempty Spawn")
    original_frontier = base["unchecked_frontier"]
    if len(frontier_raw) % 8:
        raise ValueError("unaligned context frontier")
    frontier = list(struct.iter_unpack("<2I", frontier_raw))
    if frontier != [(kind, ordinal) for kind, ordinal in original_frontier if kind in (19, 20, 21, 23)]:
        raise ValueError("context frontier is not the exact source-ordered pending subset")
    dcl3_size = struct.unpack_from("<I", base_raw, 8)[0]
    dcl3 = base_raw[28:28 + dcl3_size]
    cc, sc = struct.unpack_from("<2I", dcl3, 12)
    constants = {token: (lo, hi) for token, lo, hi, _ in struct.iter_unpack("<4I", dcl3[48:48 + 16 * cc])}
    sums = list(struct.iter_unpack("<2I", dcl3[48 + 16 * cc:48 + 16 * cc + 8 * sc]))
    wallet = GLOBALS.words(wallet_raw)
    if len(wallet) != 6:
        raise ValueError("invalid wallet framing")
    wallet_present = wallet[0] != ABSENT
    tool_count = len(base["tools"]) + len(base["forks"]) + int(wallet_present)
    if wallet_present:
        if wallet[0] >= TOKENS_MAX or any(token not in constants for token in wallet[1:4]) or wallet[4] != tool_count - 1:
            raise ValueError("invalid wallet nominal bounds/tool ID")
        spend, charge = [constants[token][0] + (constants[token][1] << 32) for token in wallet[1:3]]
        if charge == 0 or charge > spend:
            raise ValueError("unchecked wallet numeric policy")
    elif wallet != [ABSENT] * 6:
        raise ValueError("absent wallet has metadata")
    state = []
    for row in GLOBALS.rows(state_raw, 24):
        name_size = struct.unpack_from("<I", row)[0]
        if name_size == 0 or name_size > len(row) - 24 or (len(row) - 4 - name_size) % 20:
            raise ValueError("invalid state name/type framing")
        name = row[4:4 + name_size].decode("utf8")
        types = list(struct.iter_unpack("<5I", row[4 + name_size:]))
        GLOBALS.TOOLS.MODEL.postfix(types, sums, constants)
        if name in {field["name"] for field in state}:
            raise ValueError("duplicate state field")
        state.append(dict(name=name, type_nodes=types))
    if wallet_present:
        if wallet[5] >= len(state) or state[wallet[5]]["name"] != "_spent":
            raise ValueError("wallet spent ID disagrees with state")
    elif any(field["name"].startswith("_paid_") or field["name"] == "_spent" for field in state):
        raise ValueError("paid state without wallet")
    data = GLOBALS.words(events_raw)
    if len(data) < 8 or data[0] not in (0, 1) or data[3] not in (0, 1):
        raise ValueError("invalid event flags")
    if any(token != ABSENT and token not in constants for token in data[1:3]):
        raise ValueError("event bound is not nominal")
    if data[4] not in (0, 1) or data[5] not in (0, 1) or data[6] != tool_count:
        raise ValueError("invalid model/tool interrupt header")
    cursor = 7 + 2 * tool_count
    if cursor >= len(data) or data[cursor] != len(base["codes"]) or len(data) != cursor + 1 + 2 * len(base["codes"]):
        raise ValueError("invalid tool/code interrupt lengths")
    tool_bits = list(zip(data[7:cursor:2], data[8:cursor:2]))
    code_bits = list(zip(data[cursor + 1::2], data[cursor + 2::2]))
    bits = [(data[4], data[5]), *tool_bits, *code_bits]
    if any(cancel not in (0, 1) or steer not in (0, 1) or cancel and not data[0] or steer and data[1] == ABSENT for cancel, steer in bits):
        raise ValueError("interrupt lacks a declared event")
    if any(steer for _, steer in code_bits) or any(pair != (0, 0) for pair in tool_bits[len(base["tools"]):]):
        raise ValueError("code/fork/wallet interrupt invariant")
    return dict(base, context_continuation=True, previous_unchecked_frontier=original_frontier, unchecked_frontier=frontier,
                wallet=None if not wallet_present else wallet, state=state, events=data[:4],
                model_interrupts=data[4:6], tool_interrupts=tool_bits, code_interrupts=code_bits, accepted_IR=False)


def protocol(data):
    if data == b"unsupported check prefix climb":
        return dict(status="unsupported", reason="actual Climb expansion unported")
    prefix = data.startswith(b"pf ")
    value = PROGRAM.protocol(b"ok " + data[3:] if prefix else data)
    if value["status"] == "ok":
        value["projection"] = projection(value["raw"])
        if prefix != bool(value["projection"]["unchecked_frontier"]):
            raise ValueError("context status disagrees with unchecked frontier")
        if prefix:
            value["status"] = "prefix"
    return value



def fixture_projection(case, oracle, token_stream, source_bytes):
    if oracle["status"] not in ("ok", "prefix"):
        return
    projected = oracle["projection"]
    if "wire" in case and oracle["raw"][:4].decode("ascii") != case["wire"]:
        raise ValueError("fixture wire intent differs: " + case["name"])
    expected = {
        "expect_state_names": tuple(field["name"] for field in projected.get("state", [])),
        "expect_wallet_absent": projected.get("wallet") is None,
        "expect_wallet_tool_id": None if projected.get("wallet") is None else projected["wallet"][4],
        "expect_tool_interrupts": tuple(projected.get("tool_interrupts", [])),
        "expect_code_interrupts": tuple(projected.get("code_interrupts", [])),
        "expect_frontier_kinds": tuple(kind for kind, _ in projected["unchecked_frontier"]),
    }
    if "expect_event_bound_names" in case:
        if FRONT.protocol(token_stream, source_bytes)["status"] != "ok":
            raise ValueError("event bound projection lacks canonical tokens")
        raw = bytes.fromhex(token_stream[3:].decode("ascii"))
        names, cursor, ordinal = {}, 0, 0
        while cursor < len(raw):
            kind, line, column, size = struct.unpack_from("<BIII", raw, cursor)
            cursor += FRONT.HEADER_BYTES
            if kind == FRONT.TOKEN_NAME:
                names[ordinal] = raw[cursor:cursor + size].decode("utf8")
            cursor += size
            ordinal += 1
        expected["expect_event_bound_names"] = tuple(names[token] for token in projected["events"][1:3])
    for name in case:
        if name.startswith("expect_"):
            if name not in expected or case[name] != expected[name]:
                raise ValueError("fixture projection intent differs: " + case["name"] + " / " + name)


def provenance(args):
    tree = ast.parse(GLOBALS.TOOLS.MODEL_RAW)
    node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "provenance")
    source = ast.get_source_segment(GLOBALS.TOOLS.MODEL_RAW.decode("utf8"), node)
    source = source.replace("bootstrap-check-model-build.py", "bootstrap-check-events-build.py").replace('"DCL2"', '"DCL5"')
    start = source.index('    paths = [composer_path,')
    end = source.index('    paths = sorted(set(paths))', start)
    source = source[:start] + "    paths = composer.input_paths()\n" + source[end:]
    namespace = dict(GLOBALS.TOOLS.MODEL.__dict__, ORACLE=ORACLE)
    exec(compile(source, str(pathlib.Path(__file__)), "exec"), namespace)
    pins = namespace["provenance"](args)
    consumed = ((GLOBALS_PATH, GLOBALS_RAW), (GLOBALS.TOOLS_PATH, GLOBALS.TOOLS_RAW),
                (GLOBALS.TOOLS.MODEL_PATH, GLOBALS.TOOLS.MODEL_RAW), (ORACLE_PATH, ORACLE_RAW), (FIXTURES_PATH, FIXTURES_RAW))
    for path, raw in consumed:
        if path.read_bytes() != raw:
            raise ValueError("consumed prefix runner input changed: " + str(path))
    paths = [GLOBALS_PATH, GLOBALS.TOOLS_PATH, pathlib.Path(__file__),
             ROOT / "scripts/bootstrap-check-globals-fixtures.py", ROOT / "scripts/bootstrap-check-events-fixtures.py",
             ROOT / "scripts/bootstrap-check-events.sh"]
    pins.extend(FRONT.pin(path) for path in paths)
    return pins


def source_mutations():
    inherited = [dict(value) for value in GLOBALS.source_mutations()]
    previous_cases = {"tool-jobs-bound-identity": "tools/jobs-wide", "tool-payment-token": "tools/paid-default"}
    changed = set()
    for mutation in inherited:
        name = mutation["name"]
        if name in FIXTURES.INHERITED_MUTATION_CASES:
            if mutation["case"] != previous_cases[name]:
                raise ValueError("inherited mutation case changed before context adaptation: " + name)
            mutation["case"] = FIXTURES.INHERITED_MUTATION_CASES[name]
            changed.add(name)
    if changed != set(FIXTURES.INHERITED_MUTATION_CASES):
        raise ValueError("unused inherited mutation case adaptation")
    return tuple(inherited) + tuple(FIXTURES.source_mutations())


def fixture_contracts(args):
    pins = provenance(args)
    if args.out.exists() and any(args.out.iterdir()):
        raise ValueError("fixture preflight output must be empty")
    args.out.mkdir(parents=True, exist_ok=True)
    failures, inputs = [], []
    try:
        for index, case in enumerate(fixtures()):
            directory = args.out / str(index)
            directory.mkdir()
            source = directory / "source.hl"
            source.write_text(case["source"], encoding="utf8")
            inputs.append(FRONT.pin(source))
            phase = PROGRAM.run(args, directory, "oracle-phase", [args.oracle, "phase", source]).decode("ascii")
            result = dict(name=case["name"], expected=case["phase"], actual=phase, passed=case["phase"] == phase)
            failures.extend([] if result["passed"] else [result])
            FRONT.write_json(directory / "contract.json", result)
        FRONT.write_json(args.out / "summary.json", dict(cases=len(fixtures()), failures=failures, candidate_executed=False, success=not failures))
        return int(bool(failures))
    finally:
        PROGRAM.verify_pins(pins + inputs)


BASE.update(ORACLE=ORACLE, fixtures=fixtures, protocol=protocol, projection=projection, provenance=provenance, source_mutations=source_mutations, fixture_projection=fixture_projection)
for name in ("main", "execute_run", "compare"):
    node = next(node for node in GLOBALS.TOOLS.FOUNDATION_TREE.body if isinstance(node, ast.FunctionDef) and node.name == name)
    text = ast.get_source_segment(GLOBALS.TOOLS.FOUNDATION_TEXT, node)
    text = text.replace('semantic = phase in ("ok", "semantic_error")', 'semantic = phase in ("prefix", "ok", "semantic_error")')
    text = text.replace('if status == "ok":\n        result["projection"]', 'if status in ("prefix", "ok"):\n        result["projection"]')
    text = text.replace('"valid_declaration_cases": counts["ok"],', '"valid_declaration_cases": counts["ok"], "checked_prefix_cases": counts["prefix"],')
    text = text.replace("bootstrap-check.sh", "bootstrap-check-events.sh").replace('"DCL1"', '"DCL5"')
    text = text.replace('"strict model-free Const/Type semantic foundation only"', repr(BOUNDARY))
    text = text.replace('"HL lexer -> internal HL whole-program parser -> strict Const/Type declarations"', repr(BOUNDARY))
    if name == "compare":
        anchor = '    expected_tokens = PROGRAM.run(args, directory, "oracle-tokens", [args.oracle, "tokens", source])'
        guard = '    diagnostic = case.get("expected_diagnostic_contains")\n    if diagnostic is not None and diagnostic not in oracle.get("message", ""):\n        raise ValueError("reviewed diagnostic priority differs: " + case["name"])\n'
        if text.count(anchor) != 1:
            raise ValueError("diagnostic comparison anchor changed")
        text = text.replace(anchor, guard + anchor + '\n    fixture_projection(case, oracle, expected_tokens, source.stat().st_size)')
        text = text.replace('    FRONT.write_json(directory / "result.json", result)', '    result["context_continuation"] = oracle.get("projection", {}).get("context_continuation")\n    result["accepted_IR"] = False\n    FRONT.write_json(directory / "result.json", result)')
    if name == "execute_run":
        text = text.replace('"subset": bool(args.case),', '"context_success_projections": sum(value.get("context_continuation") is True for value in results), "tools_only_spawn_frontier_projections": sum(value.get("context_continuation") is False for value in results), "accepted_IR": False, "subset": bool(args.case),')
    exec(compile(text, str(pathlib.Path(__file__)), "exec"), BASE)


if __name__ == "__main__":
    try:
        if "--fixture-contracts-only" in sys.argv:
            sys.argv.remove("--fixture-contracts-only")
            sys.exit(fixture_contracts(BASE["arguments"]()))
        sys.exit(BASE["main"]())
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        print("bootstrap-check-events: " + str(error), file=sys.stderr)
        sys.exit(1)
