import ast
import importlib.util
import pathlib
import re
import struct
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOLS_PATH = ROOT / "scripts/bootstrap-check-tools.py"
TOOLS_RAW = TOOLS_PATH.read_bytes()
spec = importlib.util.spec_from_file_location("globals_runner_tools", TOOLS_PATH)
TOOLS = importlib.util.module_from_spec(spec)
exec(compile(TOOLS_RAW, str(TOOLS_PATH), "exec"), TOOLS.__dict__)
BASE, PROGRAM, FRONT = TOOLS.BASE, TOOLS.PROGRAM, TOOLS.FRONT
ORACLE = BASE["module"]("globals_runner_oracle", "bootstrap-check-globals-oracle.py")
FIXTURES = BASE["module"]("globals_runner_fixtures", "bootstrap-check-globals-fixtures.py")
ABSENT, TOKENS_MAX, OUTPUT_BYTES_MAX = TOOLS.ABSENT, TOOLS.TOKENS_MAX, PROGRAM.OUTPUT_BYTES_MAX
BOUNDARY = "Spawn present: original tools-only frontier. Zero Spawn: forks/codes/listings metadata; wallet/state/events/interrupts/functions/bodies unchecked; prefix is never accepted IR."


def fixtures():
    cases = [dict(case) for case in TOOLS.fixtures()]
    for case in cases:
        if case["name"] in FIXTURES.PHASE_CHANGES:
            before, after, reason = FIXTURES.PHASE_CHANGES[case["name"]]
            if case["phase"] != before:
                raise ValueError("old fixture phase no longer matches reviewed boundary: " + case["name"])
            case.update(phase=after, previous_tools_phase=before, expected_phase_basis=reason + "; source review only, UNEXECUTED")
    return cases + FIXTURES.fixtures()


def words(raw):
    if len(raw) % 4:
        raise ValueError("unaligned globals words")
    return [value[0] for value in struct.iter_unpack("<I", raw)]


def rows(raw, minimum):
    if len(raw) < 4:
        raise ValueError("missing globals count")
    count, at, result = words(raw[:4])[0], 4, []
    if count > TOKENS_MAX:
        raise ValueError("globals count exceeds token domain")
    for _ in range(count):
        if at + 4 > len(raw):
            raise ValueError("missing globals row length")
        size = words(raw[at:at + 4])[0]
        at += 4
        if size < minimum or size > len(raw) - at:
            raise ValueError("invalid globals row byte length")
        result.append(raw[at:at + size])
        at += size
    if at != len(raw):
        raise ValueError("trailing globals row bytes")
    return result


def projection(raw):
    if raw[:4] == b"DCL3":
        base = TOOLS.projection(raw)
        if not any(kind == 24 for kind, _ in base["unchecked_frontier"]):
            raise ValueError("tools-only result lacks nonempty Spawn boundary")
        return dict(base, guarded_continuation=False)
    if len(raw) < 28 or raw[:4] != b"DCL4":
        raise ValueError("missing guarded globals header")
    version, *lengths = struct.unpack_from("<6I", raw, 4)
    if version != 4 or any(size > OUTPUT_BYTES_MAX for size in lengths) or len(raw) != 28 + sum(lengths):
        raise ValueError("invalid globals version/byte lengths")
    sections, at = [], 28
    for size in lengths:
        sections.append(raw[at:at + size])
        at += size
    base_raw, fork_raw, code_raw, listing_raw, finds_raw = sections
    base = TOOLS.projection(base_raw)
    if any(kind == 24 for kind, _ in base["unchecked_frontier"]):
        raise ValueError("continuation crossed nonempty Spawn boundary")
    header = struct.unpack_from("<11I", base_raw, 4)
    cc, sc = header[2:4]
    constants = {token: (lo, hi) for token, lo, hi, _ in struct.iter_unpack("<4I", base_raw[48:48 + 16 * cc])}
    sums = list(struct.iter_unpack("<2I", base_raw[48 + 16 * cc:48 + 16 * cc + 8 * sc]))
    fork_words = words(fork_raw)
    if not fork_words or fork_words[0] > TOKENS_MAX or len(fork_words) != 1 + 2 * fork_words[0]:
        raise ValueError("invalid forks framing")
    forks = list(zip(fork_words[1::2], fork_words[2::2]))
    if any(token >= TOKENS_MAX or mode not in (0, 1) for token, mode in forks):
        raise ValueError("invalid fork token/mode")
    if sum(kind == 25 for kind, _ in base["unchecked_frontier"]) != len(forks):
        raise ValueError("fork count disagrees with original AST frontier")
    regular_count = len(base["tools"])
    all_count = regular_count + len(forks)
    codes = []
    for row in rows(code_raw, 36):
        data = words(row)
        owner, count = data[:2]
        if owner >= TOKENS_MAX or count > all_count or len(data) != 9 + count:
            raise ValueError("invalid code owner/nested framing")
        nested, bounds, wait = data[2:2 + count], data[2 + count:8 + count], data[-1]
        if not nested or any(value >= all_count for value in nested) or len(set(nested)) != count:
            raise ValueError("invalid code nested tool IDs")
        if any(bound not in constants for bound in bounds) or wait != ABSENT and wait >= TOKENS_MAX:
            raise ValueError("invalid code nominal bound/wait reference")
        values = [lo + (hi << 32) for lo, hi in (constants[bound] for bound in bounds)]
        if values[1] == 0 or values[1] > values[0]:
            raise ValueError("invalid checked code parallel limit")
        codes.append(dict(name_token=owner, tools=nested, bounds=[(bound, *constants[bound]) for bound in bounds], wait=None if wait == ABSENT else wait))
    listings = []
    for row in rows(listing_raw, 20):
        owner, bound, effect, paid, pc = struct.unpack_from("<5I", row)
        if owner >= TOKENS_MAX or bound not in constants or effect not in (0, 1, 2) or paid not in (0, 1):
            raise ValueError("invalid listing owner/bound/effect/paid")
        scalar = struct.pack("<5I", 3, ABSENT, ABSENT, 0, 0)
        tool_row = struct.pack("<8I", owner, pc, 20, ABSENT, effect, 0, ABSENT, paid) + scalar + row[20:]
        decoded = TOOLS.tool_projection(struct.pack("<2I", 1, len(tool_row)) + tool_row, sums, constants)[0]
        listings.append(dict(name_token=owner, bound=(bound, *constants[bound]), effect=effect, paid=bool(paid), params=decoded["params"]))
    for kind, values in ((14, codes), (16, listings)):
        if sum(tag == kind for tag, _ in base["unchecked_frontier"]) != len(values):
            raise ValueError("globals count disagrees with original AST frontier")
    find_words = words(finds_raw)
    if not find_words or len(find_words) != 1 + 2 * find_words[0] or find_words[0] > regular_count:
        raise ValueError("invalid finds framing")
    finds = list(zip(find_words[1::2], find_words[2::2]))
    if any(tool >= regular_count or listing >= len(listings) for tool, listing in finds):
        raise ValueError("invalid finds ID")
    if [tool for tool, _ in finds] != sorted({tool for tool, _ in finds}):
        raise ValueError("finds IDs not unique source order")
    return dict(base, guarded_continuation=True, forks=forks, codes=codes, listings=listings, finds=finds)


def protocol(data):
    if data == b"unsupported check prefix climb":
        return dict(status="unsupported", reason="actual Climb expansion unported")
    prefix = data.startswith(b"pf ")
    value = PROGRAM.protocol(b"ok " + data[3:] if prefix else data)
    if value["status"] == "ok":
        value["projection"] = projection(value["raw"])
        if prefix != bool(value["projection"]["unchecked_frontier"]):
            raise ValueError("globals status disagrees with retained pending frontier")
        if prefix:
            value["status"] = "prefix"
    return value


def provenance(args):
    tree = ast.parse(TOOLS.MODEL_RAW)
    node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "provenance")
    source = ast.get_source_segment(TOOLS.MODEL_RAW.decode("utf8"), node)
    source = source.replace("bootstrap-check-model-build.py", "bootstrap-check-globals-build.py").replace('"DCL2"', '"DCL4"')
    start = source.index('    paths = [composer_path,')
    end = source.index('    paths = sorted(set(paths))', start)
    source = source[:start] + "    paths = composer.input_paths()\n" + source[end:]
    namespace = dict(TOOLS.MODEL.__dict__, ORACLE=ORACLE)
    exec(compile(source, str(pathlib.Path(__file__)), "exec"), namespace)
    pins = namespace["provenance"](args)
    if TOOLS_PATH.read_bytes() != TOOLS_RAW:
        raise ValueError("consumed tools runner changed")
    pins.extend(FRONT.pin(path) for path in (TOOLS_PATH, pathlib.Path(__file__), ROOT / "scripts/bootstrap-check-globals-fixtures.py", ROOT / "scripts/bootstrap-check-globals.sh"))
    return pins


def source_mutations():
    inherited = [dict(value) for value in TOOLS.source_mutations()]
    for value in inherited:
        if value["name"] == "tool-variant-namespace":
            tail = '\n        return ck_failed(ck_error(tokens, offsets, token, "tool \'"'
            value["before"] += tail
            value["after"] += tail
        if value["name"] == "tool-row-framing":
            text = (ROOT / "compiler/check/tools.hl").read_text()
            body = re.search(r"^fn tk_record\b.*?^}", text, re.M | re.S).group()
            if body.count(value["before"]) != 1:
                raise ValueError("tool row framing mutation anchor changed")
            value["before"], value["after"] = body, body.replace(value["before"], value["after"])
    return tuple(inherited) + tuple(FIXTURES.source_mutations())


def fixture_contracts(args):
    pins = provenance(args)
    if args.out.exists() and any(args.out.iterdir()):
        raise ValueError("fixture preflight output must be empty")
    args.out.mkdir(parents=True, exist_ok=True)
    failures, inputs = [], []
    cases = fixtures()
    try:
        for index, case in enumerate(cases):
            directory = args.out / str(index)
            directory.mkdir()
            source = directory / "source.hl"
            source.write_text(case["source"], encoding="utf8")
            inputs.append(FRONT.pin(source))
            phase = PROGRAM.run(args, directory, "oracle-phase", [args.oracle, "phase", source]).decode("ascii")
            result = dict(name=case["name"], expected=case["phase"], actual=phase, passed=case["phase"] == phase)
            if not result["passed"]:
                failures.append(result)
            FRONT.write_json(directory / "contract.json", result)
        FRONT.write_json(args.out / "summary.json", dict(cases=len(cases), failures=failures, candidate_executed=False, success=not failures))
        return 1 if failures else 0
    finally:
        PROGRAM.verify_pins(pins + inputs)


BASE.update(ORACLE=ORACLE, fixtures=fixtures, protocol=protocol, projection=projection, provenance=provenance, source_mutations=source_mutations)
for name in ("main", "execute_run", "compare"):
    node = next(node for node in TOOLS.FOUNDATION_TREE.body if isinstance(node, ast.FunctionDef) and node.name == name)
    text = ast.get_source_segment(TOOLS.FOUNDATION_TEXT, node)
    text = text.replace('semantic = phase in ("ok", "semantic_error")', 'semantic = phase in ("prefix", "ok", "semantic_error")')
    text = text.replace('if status == "ok":\n        result["projection"]', 'if status in ("prefix", "ok"):\n        result["projection"]')
    text = text.replace('"valid_declaration_cases": counts["ok"],', '"valid_declaration_cases": counts["ok"], "checked_prefix_cases": counts["prefix"],')
    text = text.replace("bootstrap-check.sh", "bootstrap-check-globals.sh").replace('"DCL1"', '"DCL4"')
    text = text.replace('"strict model-free Const/Type semantic foundation only"', repr(BOUNDARY))
    text = text.replace('"HL lexer -> internal HL whole-program parser -> strict Const/Type declarations"', repr(BOUNDARY))
    if name == "compare":
        anchor = '    expected_tokens = PROGRAM.run(args, directory, "oracle-tokens", [args.oracle, "tokens", source])'
        guard = '    diagnostic = case.get("expected_diagnostic_contains")\n    if diagnostic is not None and diagnostic not in oracle.get("message", ""):\n        raise ValueError("reviewed diagnostic priority differs: " + case["name"])\n'
        if text.count(anchor) != 1:
            raise ValueError("diagnostic comparison anchor changed")
        text = text.replace(anchor, guard + anchor)
        text = text.replace('    FRONT.write_json(directory / "result.json", result)', '    result["guarded_continuation"] = oracle.get("projection", {}).get("guarded_continuation")\n    result["accepted_IR"] = False\n    FRONT.write_json(directory / "result.json", result)')
    if name == "execute_run":
        text = text.replace('"subset": bool(args.case),', '"guarded_globals_success_projections": sum(value.get("guarded_continuation") is True for value in results), "tools_only_spawn_frontier_projections": sum(value.get("guarded_continuation") is False for value in results), "accepted_IR": False, "subset": bool(args.case),')
    exec(compile(text, str(pathlib.Path(__file__)), "exec"), BASE)


if __name__ == "__main__":
    try:
        if "--fixture-contracts-only" in sys.argv:
            sys.argv.remove("--fixture-contracts-only")
            sys.exit(fixture_contracts(BASE["arguments"]()))
        sys.exit(BASE["main"]())
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        print("bootstrap-check-globals: " + str(error), file=sys.stderr)
        sys.exit(1)
