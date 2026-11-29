import argparse
import hashlib
import importlib.abc
import importlib.util
import json
import pathlib
import re
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
SELF = pathlib.Path(__file__).resolve()
BUILDER = ROOT / "scripts/bootstrap-program-build.py"
PARTS = ("lex.hl", "parse-expr.hl", "parse-type.hl", "parse-common.hl", "parse-stmt.hl", "parse-program.hl")
DEFAULT_SOURCE_BYTES_MAX = 131072
U64_MAX = 18446744073709551615
U32_ABSENT = 4294967295
DECIMAL_DIGITS_MAX = 20
INITIAL_STEPS_MAX = 2
CONSTANT = re.compile(r"^const ([A-Za-z_][A-Za-z_0-9]*): u64 = ([0-9]+)$", re.MULTILINE)
KIND = "integrated whole-program parser profile source composition, no parser execution"


class CapturedLoader(importlib.abc.Loader):
    def __init__(self, path, raw):
        self.path, self.raw = path, raw

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__file__ = str(self.path)
        exec(compile(self.raw, str(self.path), "exec"), module.__dict__)


def input_paths():
    return [SELF, BUILDER, *(ROOT / "compiler/front" / name for name in PARTS)]


def capture():
    return {path: path.read_bytes() for path in input_paths()}


def verify_captured(captured):
    if set(captured) != set(input_paths()):
        raise ValueError("profile composition input inventory differs")
    for path, raw in captured.items():
        if not isinstance(raw, bytes) or path.read_bytes() != raw:
            raise ValueError("profile composition input changed: " + str(path))


def load_builder(captured):
    verify_captured(captured)
    loader = CapturedLoader(BUILDER, captured[BUILDER])
    spec = importlib.util.spec_from_loader("bootstrap_program_profile_canonical", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    verify_captured(captured)
    return module


def pin(path, raw):
    return {"path": str(path), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def formulas():
    return [
        ("lx_source_bytes_max", "N", lambda n: n),
        ("lx_source_conversion_bytes_max", "3*N", lambda n: 3 * n),
        ("lx_tokens_bytes_max", "21*N+13", lambda n: 21 * n + 13),
        ("lx_result_bytes_max", "3+2*(21*N+13)", lambda n: 3 + 2 * (21 * n + 13)),
        ("ex_source_bytes_max", "N", lambda n: n),
        ("ex_tokens_max", "N+1", lambda n: n + 1),
        ("ex_input_bytes_max", "3+2*(21*N+13)", lambda n: 3 + 2 * (21 * n + 13)),
        ("ex_input_conversion_bytes_max", "3*(3+2*(21*N+13))", lambda n: 3 * (3 + 2 * (21 * n + 13))),
        ("ex_offsets_bytes_max", "4*(N+1)", lambda n: 4 * (n + 1)),
        ("ex_nodes_bytes_max", "32*(N+1)", lambda n: 32 * (n + 1)),
        ("ex_edges_bytes_max", "16*(N+1)", lambda n: 16 * (n + 1)),
        ("ex_arena_bytes_max", "16+48*(N+1)", lambda n: 16 + 48 * (n + 1)),
        ("ex_result_bytes_max", "3+2*(16+48*(N+1))", lambda n: 3 + 2 * (16 + 48 * (n + 1))),
        ("ex_visits_max", "64*(N+1)", lambda n: 64 * (n + 1)),
        ("ty_source_bytes_max", "N", lambda n: n),
        ("ty_source_positions_max", "N+1", lambda n: n + 1),
        ("ty_encoded_bytes_max", "3+2*(21*N+13)", lambda n: 3 + 2 * (21 * n + 13)),
        ("ty_encoded_conversion_bytes_max", "3*(3+2*(21*N+13))", lambda n: 3 * (3 + 2 * (21 * n + 13))),
        ("pg_tokens_bytes_max", "21*N+13", lambda n: 21 * n + 13),
        ("pg_tokens_max", "N+1", lambda n: n + 1),
        ("pg_output_bytes_max", "1024*(N+1)", lambda n: 1024 * (n + 1)),
        ("pg_wire_text_bytes_max", "2*1024*(N+1)", lambda n: 2 * 1024 * (n + 1)),
        ("pg_result_bytes_max", "3+2*1024*(N+1)", lambda n: 3 + 2 * 1024 * (n + 1)),
        ("pg_transport_text_bytes_max", "2*(3+2*1024*(N+1))", lambda n: 2 * (3 + 2 * 1024 * (n + 1))),
        ("pg_message_bytes_max", "2*N+1024", lambda n: 2 * n + 1024),
        ("ps_visits_max", "8*(N+1)", lambda n: 8 * (n + 1)),
    ]


def integrated_source(captured, builder):
    texts = [captured[ROOT / "compiler/front" / name].decode("utf8") for name in PARTS]
    lexer = texts[0][texts[0].index("const "):texts[0].index("\non tokenize(input:")]
    lexer = re.sub(r"^tool [^\n]*\n", "", lexer, flags=re.MULTILINE)
    lexer = builder.namespace(lexer, "lx_")
    entry = builder.entry_source()
    entry = builder.replace_once(entry, "\non parse(input:", '''
fn source_pipeline(input: text) -> text {
  let tokens = lx_tokenize(input)
  if before(tokens, " ") != "ok" { return tokens }
  return pg_parse(tokens)
}

on source(input: text) -> text { return source_pipeline(input) }

on parse(input:''')
    entry = builder.replace_once(entry, "    ok(input) => {\n      let result = pg_parse(input)",
                                 "    ok(rawsource) => {\n      let result = source_pipeline(rawsource)")
    parts = ["harness front_parse_program_profile\n", "const pg_result_bytes_max: u64 = 268437507\n", lexer,
             builder.expression_source(texts[1]), builder.type_source(texts[2]), *texts[3:], entry]
    source = "\n".join(parts)
    for alias in ("ex_tokens_bytes_max", "ty_tokens_bytes_max"):
        source = builder.replace_once(source, "const " + alias + ": u64 = 2752525\n", "")
        source = re.sub(r"\b" + alias + r"\b", "pg_tokens_bytes_max", source)
    handlers = source.index("\non source(input:")
    source = builder.ordered_functions(source[:handlers]) + source[handlers:]
    if source.index("fn source_pipeline(") >= source.index("\non "):
        raise ValueError("source pipeline must precede every handler")
    if len(re.findall(r"^tool ", source, re.MULTILINE)) != 2:
        raise ValueError("integrated source must have only canonical parser tools")
    if 'on parse(input: text) -> text { return pg_parse(input) }' not in source:
        raise ValueError("canonical token parse handler changed")
    return source


def substitute(source, n, builder):
    if type(n) is not int or not 1 <= n <= U64_MAX:
        raise ValueError("source policy is not a positive u64")
    rows = []
    for name, formula, calculate in formulas():
        old, new = calculate(DEFAULT_SOURCE_BYTES_MAX), calculate(n)
        if not 0 <= new <= U64_MAX:
            raise ValueError("derived bound exceeds u64: " + name)
        if new >= U32_ABSENT:
            raise ValueError("derived bound reaches reserved u32 address: " + name)
        before = f"const {name}: u64 = {old}\n"
        after = f"const {name}: u64 = {new}\n"
        source = builder.replace_once(source, before, after)
        rows.append({"name": name, "old": old, "new": new, "formula": formula,
                     "before": before.rstrip("\n"), "after": after.rstrip("\n"), "count": 1})
    return source.encode("utf8"), rows


def preserved_bounds(source, substitutions):
    changed = {row["name"] for row in substitutions}
    fixed = {"ex_frames_bytes_max": "(64+1)*10*32", "ty_arena_bytes_max": "8+64*21",
             "ty_arena_result_bytes_max": "3+2*(8+64*21)", "ps_tasks_bytes_max": "(64*4+8)*12",
             "ex_nesting_depth_max": "64", "ty_nesting_depth_max": "64", "pg_depth_max": "64"}
    rows = []
    declarations = CONSTANT.findall(source)
    if len({name for name, _ in declarations}) != len(declarations):
        raise ValueError("duplicate numeric constant declaration")
    for name, number in declarations:
        if name.endswith("_max") and name not in changed:
            rows.append({"name": name, "value": int(number),
                         "formula": fixed.get(name, "canonical policy-independent constant"), "changed": False})
    for name, value in (("ex_frames_bytes_max", 20800), ("ty_arena_bytes_max", 1352),
                        ("ty_arena_result_bytes_max", 2707), ("ps_tasks_bytes_max", 3168),
                        ("ex_nesting_depth_max", 64), ("ty_nesting_depth_max", 64), ("pg_depth_max", 64)):
        if (name, str(value)) not in declarations:
            raise ValueError("canonical fixed bound changed: " + name)
    return rows


def converge(base, builder):
    count = len(formulas())
    steps_max = DECIMAL_DIGITS_MAX * count + INITIAL_STEPS_MAX
    n, direction, trace, previous_width = DEFAULT_SOURCE_BYTES_MAX, 0, [], None
    for step in range(steps_max):
        source, rows = substitute(base, n, builder)
        next_n = len(source)
        widths = sum(len(str(row["new"])) for row in rows)
        trace.append({"step": step, "policy_source_bytes_max": n, "generated_source_bytes": next_n,
                      "decimal_width_sum": widths})
        if next_n == n:
            return source, rows, {"seed": DEFAULT_SOURCE_BYTES_MAX, "seed_is_floor": False,
                "decimal_digits_max": DECIMAL_DIGITS_MAX, "changed_decimal_count": count,
                "initial_steps_max": INITIAL_STEPS_MAX, "steps_max": steps_max, "trace": trace,
                "argument": "Only the designated decimal declarations vary. Every formula is positive affine in N, so F(N)=fixed UTF8 bytes plus their decimal widths is monotone. After the initial step, iterates have one direction. Every nonterminal subsequent step changes at least one width in that direction; each of the changed_decimal_count widths is between 1 and decimal_digits_max. The named initial steps and decimal_digits_max*changed_decimal_count bound include the terminal equality check. Overflow, direction reversal, unchanged widths without equality, and exhaustion fail closed."}
        next_direction = 1 if next_n > n else -1
        if direction and next_direction != direction:
            raise ValueError("fixed-point iteration reversed monotone direction")
        if previous_width is not None:
            if direction * (widths - previous_width) <= 0:
                raise ValueError("fixed-point iteration did not change decimal widths monotonically")
        direction, previous_width, n = next_direction, widths, next_n
    raise ValueError("fixed-point iteration exhausted named decimal-width convergence bound")


def build(captured=None):
    captured = capture() if captured is None else captured
    verify_captured(captured)
    builder = load_builder(captured)
    base = integrated_source(captured, builder)
    source, substitutions, convergence = converge(base, builder)
    n = len(source)
    unchanged = preserved_bounds(base, substitutions)
    if len(source) != next(row["new"] for row in substitutions if row["name"] == "lx_source_bytes_max"):
        raise ValueError("generated source does not exactly fit its own input policy")
    verify_captured(captured)
    manifest = {"kind": KIND, "source_ready_only": True, "parser_executed": False,
        "source_bytes_max": n,
        "compiler_bootstrap_equivalence": False, "compiler_binary_self_fit_claim": False,
        "reused_expression_type_grammar_changes": False, "lexical_grammar_changes": False,
        "policy": {"source_bytes_max": n, "default_source_bytes_max": DEFAULT_SOURCE_BYTES_MAX,
                   "nesting_depth_max": 64, "scope": "generated integrated source UTF8 input policy only"},
        "inputs": [pin(path.relative_to(ROOT), captured[path]) for path in input_paths()],
        "substitutions": substitutions, "convergence": convergence, "preserved_bounds": unchanged,
        "adaptations": ["reuse captured canonical composer functions through importlib",
            "namespace complete lexer pure source lx_; omit lexer tool declarations and handlers",
            "retain canonical expression/type token-bound aliases to pg_tokens_bytes_max",
            "retain full program parser and token parse handler; raw source pipeline shared by source and compile",
            "order every pure function before handlers with canonical dependency ordering",
            "replace only once-anchored named numeric declarations, preserving nominal bound names"]}
    return source, manifest


def compose(n=None, captured=None):
    if n is None:
        return build(captured)
    captured = capture() if captured is None else captured
    builder = load_builder(captured)
    source, substitutions = substitute(integrated_source(captured, builder), n, builder)
    verify_captured(captured)
    return source, {"kind": "fixed input policy control composition, no parser execution",
                    "source_ready_only": True, "source_bytes_max": n,
                    "generated_source_bytes": len(source), "exact_source_fixed_point_claim": False,
                    "inputs": [pin(path.relative_to(ROOT), captured[path]) for path in input_paths()],
                    "substitutions": substitutions}


def verify_manifest(value, output=None):
    if isinstance(value, (str, pathlib.Path)):
        value = json.loads(pathlib.Path(value).read_bytes())
    if not isinstance(value, dict):
        raise ValueError("profile manifest must be an object")
    source, expected = build()
    output_pin = value.get("output")
    if not isinstance(output_pin, dict) or set(output_pin) != {"path", "bytes", "sha256"}:
        raise ValueError("invalid profile output pin")
    if not isinstance(output_pin["path"], str):
        raise ValueError("profile output path must be absolute canonical text")
    path = pathlib.Path(output_pin["path"])
    if not path.is_absolute() or str(path.resolve()) != str(path):
        raise ValueError("profile output path must be absolute canonical text")
    if output is not None and path != pathlib.Path(output).resolve():
        raise ValueError("profile output path differs from requested program")
    if path in input_paths() or type(output_pin["bytes"]) is not int:
        raise ValueError("invalid profile output pin value")
    if path.read_bytes() != source:
        raise ValueError("profile output differs from captured recomposition")
    expected["output"] = pin(path, source)
    if json.dumps(value, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("profile manifest differs from captured recomposition")
    return expected


def main():
    parser = argparse.ArgumentParser(description="Compose an exact-source-size input profile; no compiler execution or builds.")
    parser.add_argument("--out", required=True, type=pathlib.Path)
    parser.add_argument("--manifest", required=True, type=pathlib.Path)
    args = parser.parse_args()
    outputs = [args.out.resolve(), args.manifest.resolve()]
    if len(set(outputs)) != 2 or any(path in input_paths() for path in outputs):
        raise ValueError("composition outputs overlap each other or an input")
    for path in outputs:
        if path.exists():
            raise ValueError("refusing to replace existing profile evidence: " + str(path))
    captured = capture()
    source, manifest = build(captured)
    manifest["output"] = pin(outputs[0], source)
    for path in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
    verify_captured(captured)
    with outputs[0].open("xb") as stream:
        stream.write(source)
    verify_captured(captured)
    with outputs[1].open("x", encoding="utf8") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    verify_captured(captured)
    print("bootstrap program profile: " + str(len(source)) + " source bytes; SOURCE ONLY")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("bootstrap-program-profile-build: " + str(error), file=sys.stderr)
        sys.exit(1)
