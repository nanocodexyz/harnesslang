import hashlib
import importlib.util
import json
import pathlib
import re
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOLS_PATH = ROOT / "scripts/bootstrap-check-tools-oracle.py"
TOOLS_RAW = TOOLS_PATH.read_bytes()
spec = importlib.util.spec_from_file_location("globals_oracle_tools", TOOLS_PATH)
TOOLS = importlib.util.module_from_spec(spec)
exec(compile(TOOLS_RAW, str(TOOLS_PATH), "exec"), TOOLS.__dict__)
BASE = TOOLS.BASE
pin, verify, rust_sources = TOOLS.pin, TOOLS.verify, TOOLS.rust_sources
CHECK, CLIMB, PROGRAM_ORACLE, RLIB = TOOLS.CHECK, TOOLS.CLIMB, TOOLS.PROGRAM_ORACLE, TOOLS.RLIB
TEMPLATE = ROOT / "scripts/bootstrap-check-globals-oracle.rs"
PASSES = TOOLS.PASSES + ["spawns (zero-Spawn AST only)", "forks", "codes", "listings"]
KIND = "actual Rust guarded globals prefix oracle"
FUNCTIONS = ("forks", "codes", "code_tool", "nested_tools", "code_bounds", "wait_tool", "listings", "finds")
BOUNDARY = "Spawn present: exact tools DCL3 and unchanged frontier; zero Spawn: actual forks/codes/listings, DCL4 wrapping original DCL3; stop before wallet/state/events/interrupts/functions/bodies"
replace_once = TOOLS.replace_once


def source_paths():
    return list(dict.fromkeys([pathlib.Path(__file__).resolve(), TEMPLATE, TOOLS_PATH, *TOOLS.source_paths()]))


def guarded_actual(actual, check, entities):
    order = ("constants(source, &mut program, &mut globals, &mut values)?;",
             "model(source, &mut program, &mut globals, &mut values)?;", "sums(source, &mut program, &mut globals)?;",
             "settings(source, &mut program, &globals)?;", "tools(source, &mut program, &mut globals, &mut values)?;",
             "spawns(source, &mut program, &mut globals, &mut values, load)?;",
             "forks(source, &mut program, &mut globals, &mut values)?;", "codes(source, &mut program, &mut globals, &mut values)?;",
             "listings(source, &mut program, &mut globals, &mut values)?;", "wallet(source, &mut program, &globals, &mut values)?;")
    BASE.extract(check, "^    " + "\n    ".join(re.escape(call) for call in order),
                 "actual ordered prefix through listings stops before wallet", CHECK, entities)
    spawns = BASE.function(check, "spawns", CHECK, entities)
    prefix = r"\Afn spawns\([^)]*\) -> Checked<\(\)> \{\n    let variants = variant_names\(program\);\n    for item in &source.items \{\n        let Item::Spawn\(spawn\) = item else \{ continue \};\n"
    if re.match(prefix, spawns) is None or not spawns.endswith("    }\n    Ok(())\n}"):
        raise ValueError("actual spawns zero-Spawn no-op proof shape differs")
    effect = BASE.extract(check, r"^impl Globals \{.*?^}", "actual Globals.effect", CHECK, entities)
    additions = [effect]
    fields = BASE.extract(check, r"^pub const CODE_FIELDS:.*?^];", "CODE_FIELDS", CHECK, entities)
    if re.findall(r'"([^"\n]+)"', fields) != ["calls", "parallel", "timers", "timer_ms", "journal_bytes", "yield_ms"]:
        raise ValueError("actual code field projection order differs")
    additions += [fields, BASE.extract(check, r"^pub const WAITS_FIELD:[^\n]*", "WAITS_FIELD", CHECK, entities)]
    additions.extend(BASE.function(check, name, CHECK, entities) for name in FUNCTIONS)
    actual = replace_once(actual, "pub fn foundation(source: &ast::Program) -> Checked<ir::Program>",
                          "pub fn foundation(source: &ast::Program) -> Checked<(ir::Program, Option<ir::Program>)>")
    tail = "    if source.items.iter().any(|item| matches!(item, Item::Spawn(_))) { return Ok((program, None)); }\n"
    tail += "    let before = program.clone();\n" + "\n".join("    " + call for call in order[6:9])
    actual = replace_once(actual, "    Ok(program)\n}", tail + "\n    Ok((before, Some(program)))\n}")
    return actual + "\n" + "\n".join(additions)


def shared_params(source):
    original = BASE.extract(source, r"^    fn tk_params\(.*?^    }", "tool parameter projection", TOOLS.TEMPLATE, [])
    generic = replace_once(original, "fn tk_params(&mut self, declared: &ast::Tool, checked: &ir::Tool, row: &mut Vec<u8>)",
                           "fn gl_params(&mut self, declared: &[ast::Param], params: &[ir::Field], defaults: &[Option<ir::Literal>], paid: bool, row: &mut Vec<u8>)")
    for before, after in (("declared.params", "declared"), ("checked.params", "params"),
                          ("checked.defaults", "defaults"), ("checked.paid", "paid")):
        generic = generic.replace(before, after)
    generic = generic.replace(".zip(&defaults)", ".zip(defaults)")
    wrapper = "    fn tk_params(&mut self, declared: &ast::Tool, checked: &ir::Tool, row: &mut Vec<u8>) {\n"
    wrapper += "        self.gl_params(&declared.params, &checked.params, &checked.defaults, checked.paid, row);\n    }"
    return replace_once(source, original, generic + "\n\n" + wrapper)


def generate(inputs):
    if inputs[TOOLS_PATH] != TOOLS_RAW:
        raise ValueError("consumed tools oracle adapter changed")
    source, entities = TOOLS.generate(inputs)
    source = source.decode("utf8")
    check = inputs[CHECK].decode("utf8")
    actual = BASE.extract(source, r"(?<=mod actual {\n).*?(?=\n}\n\nconst SOURCE_BYTES_MAX)",
                          "tools extraction adapter", TOOLS.MODEL.TEMPLATE, [])
    source = replace_once(source, actual, guarded_actual(actual, check, entities))
    source = shared_params(source)
    source = replace_once(source, "fn contains_climb(", inputs[TEMPLATE].decode("utf8") + "\nfn contains_climb(")
    source = replace_once(source, "        Ok(program) => {", "        Ok((program, checked)) => {")
    source = replace_once(source, "hex(&Projection::render(&parsed, &program, &tokens, &frontier))",
                          "hex(&gl_render(&parsed, &program, checked.as_ref(), &tokens, &frontier))")
    return source.encode("utf8"), entities


def main():
    text = TOOLS.MODEL_RAW.decode("utf8")
    start, end = text.index("def main():"), text.index('\n\nif __name__ == "__main__":')
    text = text[start:end]
    text = replace_once(text, '"wire": "DCL2"', '"wire": "DCL4"')
    text = replace_once(text, '"ordered actual prefix through settings; no tools or later passes; Climb unsupported before prefix"', repr(BOUNDARY))
    text = text.replace("bootstrap-check-model-oracle:", "bootstrap-check-globals-oracle:")
    namespace = dict(globals(), arguments=TOOLS.MODEL.arguments)
    exec(compile(text, str(pathlib.Path(__file__).resolve()), "exec"), namespace)
    namespace["main"]()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print("bootstrap-check-globals-oracle: " + str(error), file=sys.stderr)
        sys.exit(1)
