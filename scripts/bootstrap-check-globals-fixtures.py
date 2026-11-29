PRELUDE = ("const cap: u64 = 2 const twin: u64 = 2 const zero: u64 = 0 const one: u64 = 1 "
           "const high: u64 = 4294967296 const win: u64 = 100 const size: u64 = 64 ")
MODEL = "model infer calls cap "
TOOL = "tool fetch() -> text effect none "
SPAWN = 'spawn child runs run from "not-loaded.hl" '
CODE_FIELDS = ("calls", "parallel", "timers", "timer_ms", "journal_bytes", "yield_ms")
PHASE_CHANGES = {
    "frontier/code": ("prefix", "semantic_error", "src/check/mod.rs:1925-1933 code_tool requires a model before nested tools or code fields"),
    "frontier/listing": ("prefix", "semantic_error", "src/check/mod.rs:1775 listing bound resolution rejects undeclared tools_max before params/defaults/paid"),
}
BASIS = "Actual parser.rs fork/code/listing/tool_params grammar and check/mod.rs guarded forks/codes/listings pass order; intended source phases UNEXECUTED"


def cell(name="cell", tools="fetch", fields=None):
    if fields is None:
        fields = " ".join(key + " cap" for key in CODE_FIELDS)
    nested = "tools " + tools + " " if tools else ""
    return "code " + name + " { " + nested + fields + " } "


def valid_fixtures():
    cases = {
        "empty": "",
        "fork-latest": "fork branch at latest",
        "fork-turn": "fork branch at turn",
        "fork-both": "fork first at turn fork second at latest",
        "fork-code-nested": MODEL + "fork branch at turn " + cell(tools="branch"),
        "fork-declaration-order": cell(tools="fetch, branch") + "fork branch at latest " + MODEL + TOOL,
        "code-minimal": MODEL + TOOL + cell(),
        "code-field-reorder": MODEL + TOOL + cell(fields=" ".join(key + " twin" for key in reversed(CODE_FIELDS))),
        "code-multiple": MODEL + TOOL + cell("first") + cell("second"),
        "code-multiple-nested": MODEL + TOOL + "tool update() -> bool effect external " + cell(tools="update, fetch"),
        "code-plain-blob-free-enum": MODEL + 'type mood = "ok" tool fetch() -> mood effect none ' + cell(),
        "code-waits-builtin": MODEL + TOOL + cell(fields=" ".join(key + " cap" for key in CODE_FIELDS) + " waits wait"),
        "code-waits-custom": MODEL + TOOL + cell(fields=" ".join(key + " cap" for key in CODE_FIELDS) + " waits await_cell"),
        "code-zero-timers": MODEL + TOOL + cell(fields="calls cap parallel cap timers zero timer_ms zero journal_bytes zero yield_ms zero"),
        "code-bound-identity": MODEL + TOOL + cell(fields="calls cap parallel twin timers cap timer_ms twin journal_bytes high yield_ms zero"),
        "code-pending-interrupts": MODEL + TOOL + cell(fields=" ".join(key + " cap" for key in CODE_FIELDS) + " interruptible by missing"),
        "listing-empty": "tools from listing(items, cap)() effect none",
        "listing-zero": "tools from listing(items, zero)() effect idempotent",
        "listing-wide": "tools from listing(items, high)() effect external",
        "listing-params-defaults": 'tools from listing(items, twin)(x: u64 = cap, b: bool = false, t: text = "é🙂", empty: text = "") effect external',
        "listing-enum-default": 'type mood = "" | "yes" tools from listing(items, cap)(value: mood = "yes") effect none',
        "listing-nominal": "type left = item type right = item tools from listing(items, cap)(a: left, b: right, c: list<u64, twin>) effect none",
        "listing-paid": "tools from listing(items, cap)(x: text) effect external paid by missing",
        "listing-payment-unpaid": "tools from listing(items, cap)(payment: text) effect none",
        "listing-order": "tools from listing(second, twin)() effect none tools from listing(first, cap)() effect external",
        "finds-forward": "tool search() -> text effect idempotent finds items tools from listing(items, cap)() effect external",
        "finds-attach": MODEL + "tool search() -> text or blob<size> effect none finds items tools from listing(items, cap)() effect none",
        "listed-empty-suffix": "tool items__() -> text effect none tools from listing(items, cap)() effect none",
        "wait-variant-allowed": MODEL + TOOL + "type marker = await_cell " + cell(fields=" ".join(key + " cap" for key in CODE_FIELDS) + " waits await_cell"),
        "finds-many": "tools from listing(items, cap)() effect none tool first() -> text effect none finds items tool second() -> text effect idempotent finds items",
        "finds-listing-identity": "tools from listing(first, cap)() effect none tools from listing(second, twin)() effect none tool search() -> text effect none finds second",
        "wait-before-later-listing": MODEL + TOOL + cell(fields=" ".join(key + " cap" for key in CODE_FIELDS) + " waits wait") + "tools from listing(items, cap)() effect none",
        "pending-paid-wallet": "tool charge() -> text effect external paid by missing tools from listing(items, cap)() effect none",
        "pending-functions": "fork branch at latest fn bad() -> text { return missing }",
        "pending-state": "fork branch at latest state { x: missing }",
        "pending-event": "fork branch at latest on wake(x: missing) bound cap",
        "pending-handler": "fork branch at latest on run() -> text { return missing }",
        "all-globals": MODEL + TOOL + "fork branch at turn " + cell(tools="fetch, branch") + "tools from listing(items, twin)(message: text = \"\") effect external paid by missing tool search() -> text effect none finds items",
    }
    return cases


def fork_errors():
    return {
        "fork-mode": ("fork branch at missing", "starts at 'latest' or at 'turn'"),
        "fork-builtin": ("fork len at latest", "has the name of a builtin"),
        "fork-reserved": ("fork _private at latest", "names starting with '_' are reserved"),
        "fork-constant": ("fork cap at latest", "already declared"),
        "fork-model": (MODEL + "fork infer at latest", "already declared"),
        "fork-regular-tool": (TOOL + "fork fetch at latest", "already declared"),
        "fork-duplicate": ("fork branch at latest fork branch at turn", "already declared"),
        "fork-variant": ("type result = branch fork branch at latest", "has the name of a variant"),
        "fork-blobs": (MODEL + "tool fetch() -> blob<size> effect none fork branch at latest", "a harness with blobs cannot fork"),
        "fork-name-before-mode": ("fork cap at missing", "already declared"),
        "fork-mode-before-blobs": (MODEL + "tool fetch() -> blob<size> effect none fork branch at wrong", "starts at 'latest' or at 'turn'"),
        "fork-before-code": (cell() + "fork branch at wrong", "starts at 'latest' or at 'turn'"),
    }


def code_errors():
    fields = " ".join(key + " cap" for key in CODE_FIELDS)
    cases = {
        "code-no-model": (TOOL + cell(), "needs a model declaration"),
        "code-empty-tools": (MODEL + cell(tools=""), "lists no tools"),
        "code-missing-tool": (MODEL + cell(tools="missing"), "not a declared tool"),
        "code-nested-code": (MODEL + TOOL + cell(tools="other") + cell("other"), "lists code tool 'other'"),
        "code-duplicate-tool": (MODEL + TOOL + cell(tools="fetch, fetch"), "lists tool 'fetch' twice"),
        "code-blob": (MODEL + "tool fetch() -> blob<size> effect none " + cell(), "returns a blob"),
        "code-attach": (MODEL + "tool fetch() -> text or blob<size> effect none " + cell(), "returns a blob"),
        "code-builtin": (cell("len"), "has the name of a builtin"),
        "code-reserved": (cell("_private"), "names starting with '_' are reserved"),
        "code-constant": (cell("cap"), "already declared"),
        "code-model": (MODEL + cell("infer"), "already declared"),
        "code-tool": (TOOL + cell("fetch"), "already declared"),
        "code-fork": ("fork branch at latest " + cell("branch"), "already declared"),
        "code-variant": ("type result = cell " + cell(), "has the name of a variant"),
        "code-registration-before-bodies": (cell() + cell(), "already declared"),
        "code-unknown-field": (MODEL + TOOL + cell(fields=fields + " extra cap"), "has no field 'extra'"),
        "code-unknown-bound": (MODEL + TOOL + cell(fields=fields.replace("calls cap", "calls absent")), "must be a named constant"),
        "code-duplicate-field": (MODEL + TOOL + cell(fields=fields + " calls cap"), "gives 'calls' twice"),
        "code-bound-before-duplicate": (MODEL + TOOL + cell(fields=fields + " calls absent"), "must be a named constant"),
        "code-parallel-exceeds": (MODEL + TOOL + cell(fields=fields.replace("calls cap", "calls one")), "exceeds calls"),
        "code-parallel-zero": (MODEL + TOOL + cell(fields=fields.replace("parallel cap", "parallel zero")), "lets no nested call start"),
        "code-nested-before-fields": (MODEL + cell(tools="missing", fields="unknown absent"), "not a declared tool"),
        "code-blob-before-fields": (MODEL + "tool fetch() -> blob<size> effect none " + cell(fields="unknown absent"), "returns a blob"),
        "wait-duplicate-field": (MODEL + TOOL + cell(fields=fields + " waits wait waits again"), "gives 'waits' twice"),
        "wait-duplicate-code": (MODEL + TOOL + cell("first", fields=fields + " waits wait") + cell("second", fields=fields + " waits wait"), "wait tool 'wait' is already declared"),
        "wait-tool": (MODEL + TOOL + cell(fields=fields + " waits fetch"), "name of another tool"),
        "wait-code-forward": (MODEL + TOOL + cell(fields=fields + " waits later") + cell("later"), "name of another tool"),
        "wait-model": (MODEL + TOOL + cell(fields=fields + " waits infer"), "name of another tool"),
        "wait-fork": (MODEL + TOOL + "fork branch at latest " + cell(fields=fields + " waits branch"), "name of another tool"),
        "wait-constant": (MODEL + TOOL + cell(fields=fields + " waits cap"), "already declared"),
        "wait-builtin": (MODEL + TOOL + cell(fields=fields + " waits len"), "has the name of a builtin"),
        "wait-reserved": (MODEL + TOOL + cell(fields=fields + " waits _private"), "names starting with '_' are reserved"),
        "code-bounds-before-wait": (MODEL + TOOL + cell(fields=fields.replace("parallel cap", "parallel zero") + " waits fetch"), "lets no nested call start"),
    }
    for missing in CODE_FIELDS:
        cases["code-missing-" + missing] = (MODEL + TOOL + cell(fields=" ".join(key + " cap" for key in CODE_FIELDS if key != missing)), "lacks '" + missing + "'")
    return cases


def listing_errors():
    return {
        "listing-builtin": ("tools from listing(len, cap)() effect none", "has the name of a builtin"),
        "listing-constant": ("tools from listing(cap, cap)() effect none", "already declared"),
        "listing-model": (MODEL + "tools from listing(infer, cap)() effect none", "already declared"),
        "listing-tool": (TOOL + "tools from listing(fetch, cap)() effect none", "already declared"),
        "listing-fork": ("fork branch at latest tools from listing(branch, cap)() effect none", "already declared"),
        "listing-code": (MODEL + TOOL + cell() + "tools from listing(cell, cap)() effect none", "already declared"),
        "listing-wait": (MODEL + TOOL + cell(fields=" ".join(key + " cap" for key in CODE_FIELDS) + " waits await_cell") + "tools from listing(await_cell, cap)() effect none", "already declared"),
        "listing-variant": ("type result = items tools from listing(items, cap)() effect none", "has the name of a variant"),
        "listing-duplicate": ("tools from listing(items, cap)() effect none tools from listing(items, cap)() effect none", "already declared"),
        "listing-separator": ("tools from listing(items__more, cap)() effect none", "its name holds no '__'"),
        "listing-trailing-underscore": ("tools from listing(items_, cap)() effect none", "does not end with '_'"),
        "listing-bound": ("tools from listing(items, missing)() effect none", "a listing's bound must be a named constant"),
        "listing-duplicate-param": ("tools from listing(items, cap)(x: text, x: text) effect none", "appears twice"),
        "listing-param-type": ("tools from listing(items, cap)(x: missing) effect none", "unknown type 'missing'"),
        "listing-param-blob": ("tools from listing(items, cap)(x: blob<size>) effect none", "cannot hold a blob"),
        "listing-default": ("tools from listing(items, cap)(x: bool = 1) effect none", "default of parameter 'x'"),
        "listing-paid-payment": ("tools from listing(items, cap)(payment: text) effect none paid by missing", "rename the declared one"),
        "listing-name-before-bound": ("tools from listing(cap, missing)() effect none", "already declared"),
        "listing-bound-before-params": ("tools from listing(items, missing)(x: missing) effect none", "a listing's bound must be a named constant"),
        "listing-params-before-defaults": ("tools from listing(items, cap)(x: bool = 1, y: missing) effect none", "unknown type 'missing'"),
        "listing-default-before-paid": ("tools from listing(items, cap)(payment: bool = 1) effect none paid by missing", "default of parameter 'payment'"),
        "finds-missing": ("tool search() -> text effect none finds missing", "which is not a listing"),
        "finds-external": ("tool search() -> text effect external finds items tools from listing(items, cap)() effect none", "its effect is none or idempotent"),
        "finds-return": ("tool search() -> bool effect none finds items tools from listing(items, cap)() effect none", "so it returns text"),
        "finds-return-enum": ('type mood = "ok" tool search() -> mood effect none finds items tools from listing(items, cap)() effect none', "so it returns text"),
        "finds-missing-before-effect": ("tool search() -> bool effect external finds missing", "which is not a listing"),
        "finds-effect-before-return": ("tool search() -> bool effect external finds items tools from listing(items, cap)() effect none", "its effect is none or idempotent"),
        "listed-tool-name": ("tool items__one() -> text effect none tools from listing(items, cap)() effect none", "named like a tool of listing 'items'"),
        "listed-underscore-suffix": ("tool items____() -> text effect none tools from listing(items, cap)() effect none", "named like a tool of listing 'items'"),
        "listed-first-separator": ("tool items__child__name() -> text effect none tools from listing(items, cap)() effect none", "named like a tool of listing 'items'"),
        "finds-before-listed-name": ("tool items__one() -> text effect none finds missing tools from listing(items, cap)() effect none", "which is not a listing"),
        "all-listings-before-finds": ("tool search() -> text effect none finds missing tools from listing(items, absent)() effect none", "a listing's bound must be a named constant"),
        "codes-before-listings": (cell() + "tools from listing(cap, missing)() effect none", "needs a model declaration"),
    }


def guard_fixtures():
    guarded = {
        "spawn-alone": SPAWN,
        "spawn-missing-bound": SPAWN.replace('"not-loaded.hl" ', '"not-loaded.hl" sessions at most missing '),
        "spawn-name-reserved": SPAWN.replace("child", "_private"),
        "spawn-invalid-fork": SPAWN + "fork branch at wrong",
        "spawn-invalid-code": SPAWN + cell(),
        "spawn-invalid-listing": SPAWN + "tools from listing(items, absent)(x: missing) effect none",
        "spawn-invalid-finds": SPAWN + "tool search() -> text effect none finds missing",
        "spawn-mixed": "fork branch at wrong " + cell() + SPAWN + "tools from listing(cap, absent)() effect none",
    }
    return guarded


def parse_fixtures():
    return {
        "fork-missing-at": "fork branch latest",
        "code-missing-tool-name": "code cell { tools }",
        "listing-missing-params": "tools from listing(items, cap) effect none",
        "listing-unclosed-params": "tools from listing(items, cap)(x: text effect none",
    }


def source_mutations():
    return [
        dict(name="globals-fork-mode", path="compiler/check/globals-forks.hl", before='if not pg_is_word(tokens, offsets, boundary, "latest") {', after="if false {", case="globals-invalid/fork-mode"),
        dict(name="globals-fork-blobs", path="compiler/check/globals-forks.hl", before='if ck_word(model_data, 17 * pg_word_bytes) != pg_absent {\n      return ck_failed(ck_error(tokens, offsets, owner, "fork tool \'" ++ name ++ "\': a fork starts from a checkpoint, which holds no blob\'s bytes, so a harness with blobs cannot fork"))', after='if false {\n      return ck_failed(ck_error(tokens, offsets, owner, "fork tool \'" ++ name ++ "\': a fork starts from a checkpoint, which holds no blob\'s bytes, so a harness with blobs cannot fork"))', case="globals-invalid/fork-blobs"),
        dict(name="globals-code-parallel", path="compiler/check/globals-codes.hl", before="if parallel_value > calls_value {", after="if false {", case="globals-invalid/code-parallel-exceeds"),
        dict(name="globals-code-zero", path="compiler/check/globals-codes.hl", before="if parallel_value == 0 {", after="if false {", case="globals-invalid/code-parallel-zero"),
        dict(name="globals-code-bound-identity", path="compiler/check/globals-codes.hl", before="let reference = ex_out_word(ck_word(bound, 0))", after="let reference = ex_out_word(ck_word(constants, 0))", case="globals/code-bound-identity"),
        dict(name="globals-listing-namespace", path="compiler/check/globals-listings.hl", before="if contains(name, \"__\") or raw[size - 1] == '_' {", after="if false {", case="globals-invalid/listing-separator"),
        dict(name="globals-finds-effect", path="compiler/check/globals-listings.hl", before="if gl_tool_effect(tools, forks, checked_id) == tk_effect_external {", after="if false {", case="globals-invalid/finds-external"),
        dict(name="globals-finds-text", path="compiler/check/globals-listings.hl", before="if not gl_tool_text(tools, forks, checked_id) {", after="if false {", case="globals-invalid/finds-return-enum"),
        dict(name="globals-listed-prefix", path="compiler/check/globals-listings.hl", before='if after(name, "__") == "" { return "" }', after='if true { return "" }', case="globals-invalid/listed-tool-name"),
    ]


def fixtures():
    cases = []
    for name, source in valid_fixtures().items():
        cases.append(dict(name="globals/" + name, source="harness sample\n" + PRELUDE + source,
                          phase="ok" if not source else "prefix", reason=BASIS))
    invalid = {**fork_errors(), **code_errors(), **listing_errors()}
    for name, (source, diagnostic) in invalid.items():
        cases.append(dict(name="globals-invalid/" + name, source="harness sample\n" + PRELUDE + source,
                          phase="semantic_error", expected_diagnostic_contains=diagnostic, reason=BASIS))
    for name, source in guard_fixtures().items():
        cases.append(dict(name="globals-guard/" + name, source="harness sample\n" + PRELUDE + source,
                          phase="prefix", wire="DCL3", reason="Any Spawn stops immediately after actual tools; no load or later semantic claim; UNEXECUTED"))
    for name, source in parse_fixtures().items():
        cases.append(dict(name="globals-parse/" + name, source="harness sample\n" + PRELUDE + source, phase="parse_error", reason=BASIS))
    cases.append(dict(name="globals-invalid/tools-before-spawn-guard", source="harness sample\n" + PRELUDE + SPAWN + "tool fetch() -> missing effect none",
                      phase="semantic_error", expected_diagnostic_contains="unknown type 'missing'", reason=BASIS))
    return cases
