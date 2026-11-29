import hashlib
import importlib.util
import json
import pathlib
import re
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
GLOBALS_PATH = ROOT / "scripts/bootstrap-check-globals-oracle.py"
GLOBALS_RAW = GLOBALS_PATH.read_bytes()
spec = importlib.util.spec_from_file_location("events_oracle_globals", GLOBALS_PATH)
GLOBALS = importlib.util.module_from_spec(spec)
exec(compile(GLOBALS_RAW, str(GLOBALS_PATH), "exec"), GLOBALS.__dict__)
BASE = GLOBALS.BASE
pin, verify, rust_sources = GLOBALS.pin, GLOBALS.verify, GLOBALS.rust_sources
CHECK, CLIMB, PROGRAM_ORACLE, RLIB = GLOBALS.CHECK, GLOBALS.CLIMB, GLOBALS.PROGRAM_ORACLE, GLOBALS.RLIB
TEMPLATE = ROOT / "scripts/bootstrap-check-events-oracle.rs"
PAID = ROOT / "src/check/handler/paid.rs"
VALUE = ROOT / "src/run/value.rs"
FUNCTIONS = ("wallet", "paid_names", "state", "paid_fields", "events", "cancel_event", "steer_event", "job_event", "resume_event", "interrupts", "code_interrupts")
PASSES = GLOBALS.PASSES + ["wallet", "state", "events", "interrupts"]
KIND = "actual Rust guarded context prefix oracle"
BOUNDARY = "Spawn present: unchanged tools DCL3/frontier; zero Spawn: actual wallet/state/events/interrupts after globals, DCL5 containing unchanged pre-context DCL4; stop before functions and all later passes; Climb unsupported; never accepted IR"
replace_once = GLOBALS.replace_once


def source_paths():
    return list(dict.fromkeys([pathlib.Path(__file__).resolve(), TEMPLATE, GLOBALS_PATH, PAID, VALUE, *GLOBALS.source_paths()]))


def context_actual(actual, check, inputs, entities):
    calls = ("constants(source, &mut program, &mut globals, &mut values)?;",
             "model(source, &mut program, &mut globals, &mut values)?;", "sums(source, &mut program, &mut globals)?;",
             "settings(source, &mut program, &globals)?;", "tools(source, &mut program, &mut globals, &mut values)?;",
             "spawns(source, &mut program, &mut globals, &mut values, load)?;",
             "forks(source, &mut program, &mut globals, &mut values)?;", "codes(source, &mut program, &mut globals, &mut values)?;",
             "listings(source, &mut program, &mut globals, &mut values)?;", "wallet(source, &mut program, &globals, &mut values)?;",
             "state(source, &mut program, &mut globals, &mut values)?;", "events(source, &mut program, &globals, &mut values)?;",
             "interrupts(source, &mut program)?;", "functions(source, &mut program, &mut globals, &mut values)?;")
    BASE.extract(check, "^    " + "\n    ".join(re.escape(call) for call in calls),
                 "actual ordered prefix through interrupts stops before functions", CHECK, entities)
    actual = replace_once(actual, "Checked<(ir::Program, Option<ir::Program>)>",
                          "Checked<(ir::Program, Option<(ir::Program, ir::Program)>)>")
    tail = "    let after_globals = program.clone();\n" + "\n".join("    " + call for call in calls[9:13])
    actual = replace_once(actual, "    Ok((before, Some(program)))", tail + "\n    Ok((before, Some((after_globals, program))))")
    additions = [BASE.function(check, name, CHECK, entities) for name in FUNCTIONS]
    for name in ("EVENT_CANCEL", "EVENT_STEER", "EVENT_RESUME", "STEER_PARAMETER", "CANCELLED_READ"):
        additions.append(BASE.extract(check, r"^pub const " + name + r":[^\n]*", name, CHECK, entities))
    helper = BASE.function(inputs[PAID].decode("utf8"), "value_field_name", PAID, entities)
    additions.append("mod handler {\nuse crate::ir::{self, Type};\n" + helper + "\n}")
    BASE.extract(inputs[VALUE].decode("utf8"), r"^    pub fn zero\(.*?^    }", "actual linked Value::zero dependency", VALUE, entities)
    return actual + "\n" + "\n".join(additions)


def generate(inputs):
    if inputs[GLOBALS_PATH] != GLOBALS_RAW:
        raise ValueError("consumed globals oracle adapter changed")
    source, entities = GLOBALS.generate(inputs)
    source = source.decode("utf8")
    actual = BASE.extract(source, r"(?<=mod actual {\n).*?(?=\n}\n\nconst SOURCE_BYTES_MAX)",
                          "globals extraction adapter", GLOBALS.TEMPLATE, [])
    source = replace_once(source, actual, context_actual(actual, inputs[CHECK].decode("utf8"), inputs, entities))
    source = replace_once(source, "use harnesslang::{effect, ir, syntax};", "use harnesslang::{effect, ir, run, syntax};")
    source = replace_once(source, "fn contains_climb(", inputs[TEMPLATE].decode("utf8") + "\nfn contains_climb(")
    source = replace_once(source, '            let status = if frontier.is_empty() { "ok" } else { "prefix" };',
                          '            let pending = if checked.is_some() { cx_frontier(&parsed) } else { frontier.clone() };\n            let status = if pending.is_empty() { "ok" } else { "prefix" };')
    source = replace_once(source, "hex(&gl_render(&parsed, &program, checked.as_ref(), &tokens, &frontier))",
                          "hex(&cx_render(&parsed, &program, checked.as_ref(), &tokens, &frontier))")
    return source.encode("utf8"), entities


def main():
    text = GLOBALS.TOOLS.MODEL_RAW.decode("utf8")
    start, end = text.index("def main():"), text.index('\n\nif __name__ == "__main__":')
    text = text[start:end]
    text = replace_once(text, '"wire": "DCL2"', '"wire": "DCL5"')
    text = replace_once(text, '"ordered actual prefix through settings; no tools or later passes; Climb unsupported before prefix"', repr(BOUNDARY))
    text = text.replace("bootstrap-check-model-oracle:", "bootstrap-check-events-oracle:")
    namespace = dict(globals(), arguments=GLOBALS.TOOLS.MODEL.arguments)
    exec(compile(text, str(pathlib.Path(__file__).resolve()), "exec"), namespace)
    namespace["main"]()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print("bootstrap-check-events-oracle: " + str(error), file=sys.stderr)
        sys.exit(1)
