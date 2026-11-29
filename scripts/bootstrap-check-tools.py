import ast
import importlib.util
import pathlib
import struct
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
MODEL_PATH = ROOT / "scripts/bootstrap-check-model.py"
MODEL_RAW = MODEL_PATH.read_bytes()
spec = importlib.util.spec_from_file_location("tools_runner_model", MODEL_PATH)
MODEL = importlib.util.module_from_spec(spec)
exec(compile(MODEL_RAW, str(MODEL_PATH), "exec"), MODEL.__dict__)
BASE = MODEL.BASE
FOUNDATION_RAW = MODEL.BASE_RAW
FOUNDATION_TEXT = FOUNDATION_RAW.decode("utf8")
FOUNDATION_TREE = ast.parse(FOUNDATION_TEXT)
PROGRAM, FRONT = MODEL.PROGRAM, MODEL.FRONT
ORACLE = BASE["module"]("tools_runner_oracle", "bootstrap-check-tools-oracle.py")
ABSENT, SOURCE_BYTES_MAX = MODEL.ABSENT, MODEL.SOURCE_BYTES_MAX
TOKENS_MAX = SOURCE_BYTES_MAX + 1
PAYMENT_REF = ABSENT - 6
HEADER_BYTES = 48
TOOL_HEADER_BYTES = 32
TYPE_BYTES = 20
PHASE_CHANGES = {
    "prefix/wrapped-blob-unseen": ("prefix", "semantic_error", "src/check/mod.rs:1098-1106: Known<Blob> is not a supported tool return"),
    "prefix/blob-first-return-only": ("prefix", "semantic_error", "src/check/mod.rs:1109-1121: attaches requires Text return and Blob attachment"),
}


def valid_fixtures():
    valid = {
        "minimal": "tool fetch() -> text effect none",
        "returns-u64": "tool fetch() -> u64 effect idempotent",
        "returns-bool": "tool fetch() -> bool effect external",
        "returns-text-enum": 'type mood = "" | "é🙂" tool fetch() -> mood effect none',
        "all-defaults": 'tool fetch(n: u64 = 18446744073709551615, named: u64 = cap, flag: bool = true, off: bool = false, message: text = "é🙂", blank: text = "") -> text effect none',
        "escaped-default": r'tool fetch(message: text = "line\nquote\"\\") -> text effect none',
        "enum-default": 'type mood = "" | "é🙂" tool fetch(value: mood = "é🙂") -> mood effect none',
        "optional-defaults": 'tool fetch(x: text, n: u64 = 0, y: bool) -> text effect none',
        "params-wrappers": "type record = item(u64) tool fetch(x: list<known<maybe<record>>, cap>) -> text effect none",
        "params-nominal-bounds": "const same: u64 = 2 type left = x type right = x tool fetch(a: left, b: right, c: list<u64, cap>, d: list<u64, same>) -> text effect none",
        "params-forward-bounds": "tool fetch(a: list<u64, later>) -> text effect none const later: u64 = 7",
        "params-zero-bound": "const zero: u64 = 0 tool fetch(a: list<u64, zero>) -> text effect none",
        "params-wide-bound": "const wide: u64 = 18446744073709551615 tool fetch(a: list<u64, wide>) -> text effect none",
        "namespace-type": "type fetch = value tool fetch() -> text effect none",
        "namespace-text-enum": 'type words = "fetch" tool fetch() -> words effect none',
        "namespace-param-builtin": "tool fetch(len: text, _local: bool) -> text effect none",
        "recoverable": "tool fetch() -> text effect external recoverable",
        "paid-none": "tool fetch() -> u64 effect none paid by missing",
        "paid-idempotent": "tool fetch() -> bool effect idempotent paid by missing",
        "paid-default": 'tool fetch(x: text = "x") -> text effect external paid by missing',
        "paid-enum": 'type mood = "ok" tool fetch() -> mood effect external paid by missing',
        "jobs": "tool fetch() -> text effect external jobs at most cap on job(notice: text) bound cap",
        "jobs-wide": "const wide: u64 = 18446744073709551615 tool fetch() -> text effect external jobs at most wide on job",
        "jobs-event-before": "on job tool fetch() -> text effect external jobs at most cap",
        "jobs-event-shape-unchecked": "tool fetch() -> text effect external jobs at most cap on job(wrong: u64) bound missing",
        "jobs-paid": "tool fetch() -> text effect external recoverable jobs at most cap paid by missing on job",
        "blob": "model infer calls cap tool fetch() -> blob<size> effect none",
        "attach": "model infer calls cap tool fetch() -> text or blob<size> effect external recoverable",
        "attach-wide": "const wide: u64 = 4294967296 model infer calls cap tool fetch() -> text or blob<wide> effect none",
        "later-passes-unchecked": 'tool fetch() -> text effect external interruptible by missing finds absent paid by missing spawn child runs run from "absent.hl" code bad { tools missing steps missing bytes missing } state { bad: missing }',
        "tool-before-model": "tool fetch() -> text effect none model infer calls cap",
        "multiple": "tool alpha() -> text effect none tool beta(n: u64 = cap) -> bool effect external recoverable",
    }
    valid.update({
        "namespace-no-model-reply-variant": "tool answer() -> text effect none",
        "namespace-no-model-entry-variant": "tool user() -> text effect none",
        "namespace-stop-value": "model infer calls cap window win tool end() -> text effect none",
        "jobs-nominal-equal-bounds": "const equal: u64 = 2 tool alpha() -> text effect external jobs at most cap tool beta() -> text effect external jobs at most equal on job",
    })
    return valid


def invalid_fixtures():
    invalid = {
        "duplicate-name": ("tool fetch() -> text effect none tool fetch() -> text effect none", "already declared"),
        "name-constant": ("tool cap() -> text effect none", "already declared"),
        "name-model": ("model infer calls cap tool infer() -> text effect none", "already declared"),
        "name-builtin": ("tool len() -> text effect none", "has the name of a builtin"),
        "name-underscore": ("tool _fetch() -> text effect none", "names starting with '_' are reserved"),
        "name-reserved": ("tool _climb_fetch() -> text effect none", "_climb_"),
        "name-variant": ("type result = fetch tool fetch() -> text effect none", "has the name of a variant"),
        "name-outcome": ("tool failed() -> text effect none", "has the name of a variant"),
        "params-duplicate": ("tool fetch(x: text, x: bool) -> text effect none", "parameter 'x' appears twice"),
        "params-unknown": ("tool fetch(x: missing) -> text effect none", "unknown type 'missing'"),
        "params-bound": ("tool fetch(x: list<u64, missing>) -> text effect none", "a list's capacity must be a named constant"),
        "params-blob": ("tool fetch(x: blob<size>) -> text effect none", "parameter 'x' cannot hold a blob"),
        "params-nested-blob": ("type box = box(blob<size>) tool fetch(x: box) -> text effect none", "parameter 'x' cannot hold a blob"),
        "params-bytes": ("tool fetch(x: bytes<size>) -> text effect none", "bytes<N>"),
        "return-unknown": ("tool fetch() -> missing effect none", "unknown type 'missing'"),
        "return-tagged": ("type result = done tool fetch() -> result effect none", "a tool returns u64, bool, text, a text enum or a blob"),
        "return-list": ("tool fetch() -> list<u64, cap> effect none", "a tool returns u64, bool, text, a text enum or a blob"),
        "return-known": ("tool fetch() -> known<text> effect none", "a tool returns u64, bool, text, a text enum or a blob"),
        "return-maybe": ("tool fetch() -> maybe<text> effect none", "a tool returns u64, bool, text, a text enum or a blob"),
        "return-bytes": ("tool fetch() -> bytes<size> effect none", "bytes<N>"),
        "return-blob-no-model": ("tool fetch() -> blob<size> effect none", "model"),
        "default-u64-bool": ("tool fetch(x: u64 = true) -> text effect none", "default of parameter 'x'"),
        "default-unknown-constant": ("tool fetch(x: u64 = missing) -> text effect none", "default of parameter 'x'"),
        "default-bool-number": ("tool fetch(x: bool = 1) -> text effect none", "default of parameter 'x'"),
        "default-text-bool": ("tool fetch(x: text = false) -> text effect none", "default of parameter 'x'"),
        "default-expression": ("tool fetch(x: u64 = 1 + 1) -> text effect none", "default of parameter 'x'"),
        "default-unary": ("tool fetch(x: bool = not false) -> text effect none", "default of parameter 'x'"),
        "default-enum-membership": ('type mood = "ok" tool fetch(x: mood = "no") -> text effect none', "default of parameter 'x'"),
        "default-list": ("tool fetch(x: list<u64, cap> = []) -> text effect none", "default of parameter 'x'"),
        "default-tagged": ("type result = done tool fetch(x: result = done) -> text effect none", "default of parameter 'x'"),
        "paid-payment-collision": ("tool fetch(payment: text) -> text effect none paid by missing", "rename the declared one"),
        "paid-blob": ("model infer calls cap tool fetch() -> blob<size> effect external paid by missing", "a paid call returns u64, bool, text or a text enum"),
        "paid-attach": ("model infer calls cap tool fetch() -> text or blob<size> effect external paid by missing", "a paid call returns u64, bool, text or a text enum"),
        "attach-nontext": ("model infer calls cap tool fetch() -> u64 or blob<size> effect none", "text or blob<N>"),
        "attach-nonblob": ("tool fetch() -> text or u64 effect none", "text or blob<N>"),
        "attach-unknown": ("tool fetch() -> text or missing effect none", "unknown type 'missing'"),
        "recoverable-none": ("tool fetch() -> text effect none recoverable", "only an external tool is recoverable"),
        "recoverable-idempotent": ("tool fetch() -> text effect idempotent recoverable", "only an external tool is recoverable"),
        "jobs-effect": ("tool fetch() -> text effect none jobs at most cap on job", "it must be external and return text"),
        "jobs-return": ("tool fetch() -> u64 effect external jobs at most cap on job", "it must be external and return text"),
        "jobs-enum": ('type mood = "ok" tool fetch() -> mood effect external jobs at most cap on job', "it must be external and return text"),
        "jobs-no-event": ("tool fetch() -> text effect external jobs at most cap", "the harness needs 'on job(notice: text) bound N'"),
        "jobs-bound": ("tool fetch() -> text effect external jobs at most missing on job", "the jobs a tool keeps running at once must be a named constant"),
        "jobs-zero": ("const zero: u64 = 0 tool fetch() -> text effect external jobs at most zero on job", "keeps at most 0 jobs"),
        "priority-name-before-params": ("tool len(x: missing) -> missing effect none", "has the name of a builtin"),
        "priority-params-before-defaults": ("tool fetch(x: bool = 1, y: missing) -> text effect none", "unknown type 'missing'"),
        "priority-defaults-before-return": ("tool fetch(x: bool = 1) -> missing effect none", "default of parameter 'x'"),
        "priority-return-before-paid": ("tool fetch(payment: text) -> missing effect none paid by missing", "unknown type 'missing'"),
        "priority-paid-before-return-shape": ("tool fetch(payment: text) -> known<text> effect none paid by missing", "rename the declared one"),
        "priority-return-before-attach": ("tool fetch() -> known<text> or missing effect none", "a tool returns u64, bool, text, a text enum or a blob"),
        "priority-attach-before-recoverable": ("tool fetch() -> text or u64 effect none recoverable", "text or blob<N>"),
        "priority-recoverable-before-jobs": ("tool fetch() -> text effect none recoverable jobs at most missing", "only an external tool is recoverable"),
        "priority-jobs-effect-before-event": ("tool fetch() -> bool effect none jobs at most missing", "it must be external and return text"),
        "priority-jobs-event-before-bound": ("tool fetch() -> text effect external jobs at most missing", "the harness needs 'on job(notice: text) bound N'"),
        "priority-tool-order": ("tool first() -> missing effect none tool len() -> text effect none", "unknown type 'missing'"),
        "priority-settings-before-tools": ("model infer calls cap settings(flag: bool = 1) tool len() -> text effect none", "default of parameter 'flag'"),
    }
    for variant in ("call", "answer", "calls", "user", "assistant", "result", "error"):
        invalid["name-synthetic-" + variant] = ("model infer calls cap tool " + variant + "() -> text effect none", "has the name of a variant")
    invalid["name-window-variant"] = ("model infer calls cap window win tool throttled() -> text effect none", "has the name of a variant")
    invalid["name-notice-variant"] = ("model infer calls cap tools from listing(items, cap)() effect none tool notice() -> text effect none", "has the name of a variant")
    for variant in ("blob", "attached"):
        invalid["name-blob-" + variant] = ("model infer calls cap tool fetch() -> blob<size> effect none tool " + variant + "() -> text effect none", "has the name of a variant")
    return invalid


def fixtures():
    cases = [dict(case) for case in MODEL.fixtures()]
    for case in cases:
        if case["name"] in PHASE_CHANGES:
            before, after, basis = PHASE_CHANGES[case["name"]]
            if case["phase"] != before:
                raise ValueError("old model fixture phase changed: " + case["name"])
            case.update(phase=after, previous_phase=before, expected_phase_basis=basis + "; source review only, not executed")
    valid = valid_fixtures()
    invalid = invalid_fixtures()
    basis = "src/syntax/parser.rs tool/tool_params grammar; src/check/mod.rs tools/defaults/paid_param/tool_jobs/variant_names; source review only, not executed"
    for name, source in sorted(valid.items()):
        cases.append(dict(name="tools/" + name, source="harness sample\n" + MODEL.PRELUDE + source,
                          phase="prefix", expected_phase_basis=basis))
    for name, (source, diagnostic) in sorted(invalid.items()):
        cases.append(dict(name="tools-invalid/" + name, source="harness sample\n" + MODEL.PRELUDE + source,
                          phase="semantic_error", expected_diagnostic_contains=diagnostic, expected_phase_basis=basis))
    return cases


def typed(raw, sums, constants):
    if not raw or len(raw) % TYPE_BYTES:
        raise ValueError("invalid tool type byte length")
    rows = list(struct.iter_unpack("<5I", raw))
    MODEL.postfix(rows, sums, constants)
    return rows


def literal(raw, at, end, ty, sums):
    if at + 8 > end:
        raise ValueError("truncated tool literal header")
    kind, size = struct.unpack_from("<2I", raw, at)
    at += 8
    if kind not in (0, 1, 2, 3) or size > SOURCE_BYTES_MAX or size > end - at:
        raise ValueError("invalid tool literal kind or byte length")
    payload = raw[at:at + size]
    if kind == 0 and size or kind == 1 and size != 8:
        raise ValueError("invalid absent/u64 tool literal")
    if kind == 2 and (size != 4 or struct.unpack("<I", payload)[0] not in (0, 1)):
        raise ValueError("invalid bool tool literal")
    if kind == 3:
        payload.decode("utf8")
    if kind:
        expected = {1: 1, 2: 2, 3: 3}[kind]
        enum_text = kind == 3 and len(ty) == 1 and ty[0][0] == 4 and sums[ty[0][1]][1] == 1
        if not enum_text and (len(ty) != 1 or ty[0][0] != expected):
            raise ValueError("tool literal and parameter type differ")
    return at + size, dict(kind=kind, bytes=size, payload_hex=payload.hex())


def tool_projection(raw, sums, constants):
    if len(raw) < 4:
        raise ValueError("missing tools count")
    count = struct.unpack_from("<I", raw)[0]
    if count > TOKENS_MAX:
        raise ValueError("tool count exceeds pg_tokens_max")
    at, tools, names = 4, [], set()
    for _ in range(count):
        if at + 4 > len(raw):
            raise ValueError("truncated tool row size")
        size = struct.unpack_from("<I", raw, at)[0]
        at += 4
        end = at + size
        if size < TOOL_HEADER_BYTES or end > len(raw):
            raise ValueError("invalid tool row byte length")
        name, pc, rb, attach, effect, recoverable, jobs, paid = struct.unpack_from("<8I", raw, at)
        at += TOOL_HEADER_BYTES
        if name >= TOKENS_MAX or name in names or pc > TOKENS_MAX or rb > end - at:
            raise ValueError("invalid tool name, parameter count or return length")
        if effect not in (0, 1, 2) or recoverable not in (0, 1) or paid not in (0, 1):
            raise ValueError("invalid tool effect/recoverable/paid code")
        names.add(name)
        for bound in (attach, jobs):
            if bound != ABSENT and bound not in constants:
                raise ValueError("tool bound lacks exact constant provenance")
        returns = typed(raw[at:at + rb], sums, constants)
        at += rb
        allowed = len(returns) == 1 and (returns[0][0] in (1, 2, 3, 8) or returns[0][0] == 4 and sums[returns[0][1]][1] == 1)
        if not allowed:
            raise ValueError("unsupported checked tool return type")
        if paid and (attach != ABSENT or returns[0][0] == 8):
            raise ValueError("paid tool has blob metadata")
        if jobs != ABSENT and constants[jobs] == (0, 0):
            raise ValueError("tool jobs bound is zero")
        if recoverable and effect != 2 or jobs != ABSENT and (effect != 2 or returns[0][0] != 3):
            raise ValueError("tool recoverable/jobs metadata inconsistent")
        if attach != ABSENT and returns[0][0] != 3:
            raise ValueError("tool attachment requires text return")
        params, param_names = [], set()
        for index in range(pc):
            if at + 8 > end:
                raise ValueError("truncated tool parameter")
            param, tb = struct.unpack_from("<2I", raw, at)
            at += 8
            synthetic = param == PAYMENT_REF
            if param in param_names or param >= TOKENS_MAX and not synthetic or tb > end - at:
                raise ValueError("invalid tool parameter name or type length")
            param_names.add(param)
            ty = typed(raw[at:at + tb], sums, constants)
            at += tb
            at, value = literal(raw, at, end, ty, sums)
            if synthetic and (not paid or index != pc - 1 or ty != [(3, ABSENT, ABSENT, 0, 0)] or value != dict(kind=3, bytes=0, payload_hex="")):
                raise ValueError("invalid synthetic payment provenance")
            params.append(dict(name_token=param, type_postfix=ty, literal=value))
        if at != end or bool(paid) != (PAYMENT_REF in param_names):
            raise ValueError("tool row length or payment presence differs")
        tools.append(dict(name_token=name, row_bytes=size, return_type_bytes=rb, return_type=returns,
                          attach_bound=None if attach == ABSENT else (attach, *constants[attach]), effect=effect,
                          recoverable=bool(recoverable), jobs_bound=None if jobs == ABSENT else (jobs, *constants[jobs]),
                          paid=bool(paid), parameter_count=pc, params=params))
    if at != len(raw):
        raise ValueError("trailing tools bytes")
    return tools


def projection(raw):
    if len(raw) < HEADER_BYTES or raw[:4] != b"DCL3":
        raise ValueError("missing DCL3 header")
    version, name, cc, sc, vc, fc, tc, mb, sb, tb, uc = struct.unpack_from("<11I", raw, 4)
    if version != 3:
        raise ValueError("invalid DCL3 version")
    fixed = HEADER_BYTES + sum(count * size for count, size in zip((cc, sc, vc, fc, tc), (16, 8, 16, 8, 20)))
    tools_at = fixed + mb + sb
    if len(raw) != tools_at + tb + uc * 8:
        raise ValueError("DCL3 section lengths differ")
    old = b"DCL2" + struct.pack("<10I", 2, name, cc, sc, vc, fc, tc, mb, sb, uc)
    old += raw[HEADER_BYTES:tools_at] + raw[tools_at + tb:]
    result = MODEL.projection(old)
    constants = {token: (lo, hi) for token, lo, hi, _ in struct.iter_unpack("<4I", raw[HEADER_BYTES:HEADER_BYTES + cc * 16])}
    sums_at = HEADER_BYTES + cc * 16
    sums = list(struct.iter_unpack("<2I", raw[sums_at:sums_at + sc * 8]))
    result["tools"] = tool_projection(raw[tools_at:tools_at + tb], sums, constants)
    if sum(kind == 13 for kind, _ in result["unchecked_frontier"]) != len(result["tools"]):
        raise ValueError("every checked Tool must remain explicit unchecked frontier")
    return result


def protocol(data):
    if data == b"unsupported check prefix climb":
        return {"status": "unsupported", "reason": "actual ASTClimb declaration expansion not ported"}
    prefix = data.startswith(b"pf ")
    value = PROGRAM.protocol(b"ok " + data[3:] if prefix else data)
    if value["status"] == "ok":
        value["projection"] = projection(value["raw"])
        if prefix != bool(value["projection"]["unchecked_frontier"]):
            raise ValueError("status disagrees with unchecked frontier")
        if prefix:
            value["status"] = "prefix"
    return value


def protocol_contracts():
    word = lambda *values: struct.pack("<" + "I" * len(values), *values)
    scalar = lambda kind: word(kind, ABSENT, ABSENT, 0, 0)
    param = lambda name, kind, literal_kind, value: word(name, TYPE_BYTES) + scalar(kind) + word(literal_kind, len(value)) + value
    params = param(20, 1, 1, struct.pack("<Q", 18446744073709551615))
    params += param(21, 2, 2, word(0)) + param(PAYMENT_REF, 3, 3, b"")
    header = word(10, 3, TYPE_BYTES, ABSENT, 2, 1, 2, 1)
    row = header + scalar(3) + params
    tools = word(1, len(row)) + row
    constants, sums, settings, frontier = word(2, 8, 0, 0), word(ABSENT, 0) * 3, word(0), word(13, 0)
    base = constants + sums + settings
    encode = lambda section, pending=frontier: b"DCL3" + word(3, 1, 1, 3, 0, 0, 0, 0, len(settings), len(section), len(pending) // 8) + base + section + pending
    decoded = projection(encode(tools))
    old = MODEL.projection(b"DCL2" + word(2, 1, 1, 3, 0, 0, 0, 0, len(settings), 1) + base + frontier)
    if {key: value for key, value in decoded.items() if key != "tools"} != old:
        raise ValueError("synthetic DCL3 changed DCL2 fixed/settings/frontier fields")
    checked = decoded["tools"][0]
    if checked["jobs_bound"] != (2, 8, 0) or checked["params"][-1]["name_token"] != PAYMENT_REF:
        raise ValueError("synthetic tool bound/payment provenance changed")
    if checked["params"][0]["literal"]["payload_hex"] != "ffffffffffffffff" or checked["params"][1]["literal"]["payload_hex"] != "00000000":
        raise ValueError("synthetic scalar literal changed")
    if protocol(b"pf " + encode(tools).hex().encode())["status"] != "prefix":
        raise ValueError("synthetic Tool lost explicit frontier status")
    invalid = [
        tools[:4] + word(len(row) - 1) + row,
        tools + word(0),
        word(1, len(row)) + word(10, 3, TYPE_BYTES, ABSENT, 3, 1, 2, 1) + row[TOOL_HEADER_BYTES:],
        word(1, len(row)) + word(10, 3, TYPE_BYTES, ABSENT, 2, 1, 2, 0) + row[TOOL_HEADER_BYTES:],
        word(1, len(row)) + row[:-36] + param(ABSENT - 5, 3, 3, b""),
        word(1, len(row) + 1) + row[:-8] + word(3, 1) + b"x",
        word(1, len(row)) + word(10, 3, TYPE_BYTES, ABSENT, 2, 1, 3, 1) + row[TOOL_HEADER_BYTES:],
    ]
    rejected = 0
    for value in invalid:
        try:
            projection(encode(value))
        except ValueError:
            rejected += 1
    try:
        projection(encode(tools, b""))
    except ValueError:
        rejected += 1
    if rejected != len(invalid) + 1:
        raise ValueError("synthetic malformed tools contract accepted")
    return dict(kind="Python synthetic protocol only; no compiler or HL semantic evidence", valid=4, invalid_rejected=rejected)


def adapted_provenance():
    tree = ast.parse(MODEL_RAW)
    node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "provenance")
    text = ast.get_source_segment(MODEL_RAW.decode("utf8"), node)
    text = text.replace("bootstrap-check-model-build.py", "bootstrap-check-tools-build.py").replace('"DCL2"', '"DCL3"')
    start = text.index('    paths = [composer_path,')
    end = text.index('    paths = sorted(set(paths))', start)
    text = text[:start] + "    paths = composer.input_paths()\n" + text[end:]
    namespace = dict(MODEL.__dict__, ORACLE=ORACLE)
    exec(compile(text, str(pathlib.Path(__file__)), "exec"), namespace)
    return namespace["provenance"]


PROVENANCE = adapted_provenance()


def provenance(args):
    if MODEL.BASE_PATH.read_bytes() != FOUNDATION_RAW:
        raise ValueError("consumed foundation runner changed before provenance")
    pins = PROVENANCE(args)
    if MODEL.BASE_PATH.read_bytes() != FOUNDATION_RAW:
        raise ValueError("consumed foundation runner changed after provenance")
    if MODEL_PATH.read_bytes() != MODEL_RAW:
        raise ValueError("consumed model runner changed")
    pins.extend(FRONT.pin(path) for path in (MODEL_PATH, pathlib.Path(__file__), ROOT / "scripts/bootstrap-check-tools-oracle.py", ROOT / "scripts/bootstrap-check-tools.sh"))
    return pins


def source_mutations():
    return MODEL.source_mutations() + TOOL_MUTATIONS


TOOL_MUTATIONS = (
    {"name": "tool-builtin-namespace", "before": "if cd_builtin_value(tk_name) {", "after": "if false {", "case": "tools-invalid/name-builtin"},
    {"name": "tool-variant-namespace", "before": "if tk_variant_name_exists(tokens, offsets, sums, variants, token) {", "after": "if false {", "case": "tools-invalid/name-variant"},
    {"name": "tool-attachment-bound-identity", "before": "return ck_passed(hex_of(ex_out_word(ck_word(attaches, 2 * pg_word_bytes))))", "after": "return ck_passed(hex_of(ex_out_word(ck_word(constants, 0))))", "case": "tools/attach"},
    {"name": "tool-return-allowed", "before": "if not tk_returns_allowed(sums, returns) {", "after": "if false {", "case": "tools-invalid/return-known"},
    {"name": "tool-enum-return", "before": "return cs_text_enum(sums, returns)", "after": "return false", "case": "tools/returns-text-enum"},
    {"name": "tool-attachment-shape", "before": "if cs_plain(returns, ct_ir_text) and cs_plain(attaches, ct_ir_blob) {", "after": "if cs_plain(returns, ct_ir_text) {", "case": "tools-invalid/attach-nonblob"},
    {"name": "tool-recoverable-class", "before": 'if class == tk_effect_external { return "" }', "after": 'if class == tk_effect_idempotent { return "" }', "case": "tools/recoverable"},
    {"name": "tool-jobs-effect", "before": "if tk_effect(events, at) != tk_effect_external or not cs_plain(returns, ct_ir_text) {", "after": "if tk_effect(events, at) != tk_effect_none or not cs_plain(returns, ct_ir_text) {", "case": "tools/jobs"},
    {"name": "tool-jobs-event", "before": "if not tk_job_event(tokens, offsets, events, items) {", "after": "if false {", "case": "tools-invalid/jobs-no-event"},
    {"name": "tool-jobs-zero", "before": "if ck_word(bound, pg_word_bytes) == 0 and ck_word(bound, 2 * pg_word_bytes) == 0 {", "after": "if ck_word(bound, pg_word_bytes) == 1 and ck_word(bound, 2 * pg_word_bytes) == 0 {", "case": "tools-invalid/jobs-zero"},
    {"name": "tool-jobs-bound-identity", "before": "return ck_passed(hex_of(ex_out_word(ck_word(bound, 0))))", "after": "return ck_passed(hex_of(ex_out_word(ck_word(constants, 0))))", "case": "tools/jobs-wide"},
    {"name": "tool-paid-blob", "before": "if checked_present != 0 or cs_plain(returns, ct_ir_blob) {", "after": "if false {", "case": "tools-invalid/paid-blob"},
    {"name": "tool-payment-collision", "before": 'if ck_name(tokens, offsets, tk_checked_token) == "payment" {', "after": 'if ck_name(tokens, offsets, tk_checked_token) == "Payment" {', "case": "tools-invalid/paid-payment-collision"},
    {"name": "tool-payment-token", "before": "ex_expect(tk_payment_ref == pg_absent - 6, tk_payment_ref)", "after": "ex_expect(tk_payment_ref == pg_absent - 6, pg_absent - 5)", "case": "tools/paid-default"},
    {"name": "tool-absent-default", "before": "return cs_literal(0, tk_empty)", "after": "return cs_literal(3, tk_empty)", "case": "tools/optional-defaults"},
    {"name": "tool-effect-code", "before": "let third = ex_expect(cd_field_bytes <= tk_tool_header_bytes - len(out), tk_effect(events, at))", "after": "let third = ex_expect(cd_field_bytes <= tk_tool_header_bytes - len(out), tk_effect_none)", "case": "tools/returns-u64"},
    {"name": "tool-row-framing", "before": "push out ex_out_word(len(row))", "after": "push out ex_out_word(len(row) - pg_word_bytes)", "case": "tools/minimal"},
)
BASE.update(ORACLE=ORACLE, fixtures=fixtures, protocol=protocol, projection=projection, provenance=provenance, source_mutations=source_mutations, protocol_contracts=protocol_contracts)
if MODEL.BASE_PATH.read_bytes() != FOUNDATION_RAW:
    raise ValueError("consumed foundation runner changed before adaptation")
for name in ("main", "execute_run", "compare"):
    path = MODEL.BASE_PATH
    node = next(node for node in FOUNDATION_TREE.body if isinstance(node, ast.FunctionDef) and node.name == name)
    text = ast.get_source_segment(FOUNDATION_TEXT, node)
    if name == "compare":
        text = text.replace('semantic = phase in ("ok", "semantic_error")', 'semantic = phase in ("prefix", "ok", "semantic_error")')
        text = text.replace('if status == "ok":\n        result["projection"]', 'if status in ("prefix", "ok"):\n        result["projection"]')
        anchor = '    expected_tokens = PROGRAM.run(args, directory, "oracle-tokens", [args.oracle, "tokens", source])'
        guard = '    diagnostic = case.get("expected_diagnostic_contains")\n    if diagnostic is not None and diagnostic not in oracle.get("message", ""):\n        raise ValueError("source-reviewed diagnostic priority differs: " + case["name"])\n'
        if text.count(anchor) != 1:
            raise ValueError("missing diagnostic intent comparison anchor")
        text = text.replace(anchor, guard + anchor)
    text = text.replace("bootstrap-check.sh", "bootstrap-check-tools.sh").replace('"DCL1"', '"DCL3"')
    text = text.replace('"strict model-free Const/Type semantic foundation only"', '"complete ordered tools metadata; STOP before spawns; every Tool remains frontier"')
    text = text.replace('"HL lexer -> internal HL whole-program parser -> strict Const/Type declarations"', '"HL lexer -> actual HL parser -> complete tools metadata; not accepted IR"')
    text = text.replace('"valid_declaration_cases": counts["ok"],', '"valid_declaration_cases": counts["ok"], "checked_prefix_cases": counts["prefix"],')
    text = text.replace('"process_seconds_max": args.seconds_max,', '"process_seconds_max": args.seconds_max, "phase_changes": PHASE_CHANGES, "synthetic_protocol_contracts": protocol_contracts(),')
    BASE["PHASE_CHANGES"] = PHASE_CHANGES
    exec(compile(text, str(path), "exec"), BASE)

if MODEL.BASE_PATH.read_bytes() != FOUNDATION_RAW:
    raise ValueError("consumed foundation runner changed after adaptation")


if __name__ == "__main__":
    try:
        sys.exit(BASE["main"]())
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        print("bootstrap-check-tools: " + str(error), file=sys.stderr)
        sys.exit(1)
