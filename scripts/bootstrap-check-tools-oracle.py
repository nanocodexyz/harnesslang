import hashlib
import importlib.util
import json
import pathlib
import re
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
MODEL_PATH = ROOT / "scripts/bootstrap-check-model-oracle.py"
MODEL_RAW = MODEL_PATH.read_bytes()
spec = importlib.util.spec_from_file_location("tools_oracle_model", MODEL_PATH)
MODEL = importlib.util.module_from_spec(spec)
exec(compile(MODEL_RAW, str(MODEL_PATH), "exec"), MODEL.__dict__)
BASE = MODEL.BASE
pin, verify, rust_sources = MODEL.pin, MODEL.verify, MODEL.rust_sources
CHECK, CLIMB, PROGRAM_ORACLE, RLIB = MODEL.CHECK, MODEL.CLIMB, MODEL.PROGRAM_ORACLE, MODEL.RLIB
TEMPLATE = ROOT / "scripts/bootstrap-check-tools-oracle.rs"
PASSES = MODEL.PASSES + ["tools"]
KIND = "actual Rust tools prefix oracle"
FUNCTIONS = ("variant_names", "tools", "defaults", "paid_param", "tool_jobs")
replace_once = MODEL.replace_once


def source_paths():
    return list(dict.fromkeys([pathlib.Path(__file__).resolve(), TEMPLATE, MODEL_PATH, *MODEL.source_paths()]))


def generate(inputs):
    if inputs[MODEL_PATH] != MODEL_RAW:
        raise ValueError("consumed model oracle adapter changed")
    source, entities = MODEL.generate(inputs)
    source = source.decode("utf8")
    check = inputs[CHECK].decode("utf8")
    actual = BASE.extract(source, r"(?<=mod actual {\n).*?(?=\n}\n\nconst SOURCE_BYTES_MAX)",
                          "model extraction adapter", MODEL.TEMPLATE, [])
    BASE.extract(check, r"^    constants\(source, &mut program, &mut globals, &mut values\)\?;\n"
                 r"    model\(source, &mut program, &mut globals, &mut values\)\?;\n"
                 r"    sums\(source, &mut program, &mut globals\)\?;\n"
                 r"    settings\(source, &mut program, &globals\)\?;\n"
                 r"    tools\(source, &mut program, &mut globals, &mut values\)\?;(?=\n    spawns\()",
                 "actual ordered prefix stops before spawns", CHECK, entities)
    call = BASE.extract(check, r"^    tools\(source, &mut program, &mut globals, &mut values\)\?;",
                        "tools pass call", CHECK, entities)
    actual_new = replace_once(actual, "    settings(source, &mut program, &globals)?;",
                              "    settings(source, &mut program, &globals)?;\n" + call)
    for name in ("EVENT_JOB", "JOB_PARAMETER"):
        actual_new += "\n" + BASE.extract(check, r"^pub const " + name + r":[^\n]*", name, CHECK, entities)
    actual_new += "\n" + "\n".join(BASE.function(check, name, CHECK, entities) for name in FUNCTIONS)
    source = replace_once(source, actual, actual_new)
    source = replace_once(source, "use harnesslang::{ir, syntax};", "use harnesslang::{effect, ir, syntax};")
    source = replace_once(source, "        let settings = state.settings();", "        let settings = state.settings();\n        let tools = state.tools();")
    source = replace_once(source, 'let mut out = b"DCL2".to_vec();', 'let mut out = b"DCL3".to_vec();')
    source = replace_once(source, "words(&mut out, &[2, state.token(source.name.at)", "words(&mut out, &[3, state.token(source.name.at)")
    source = replace_once(source, "count(model.len()), count(settings.len()), count(frontier.len() / 8)",
                          "count(model.len()), count(settings.len()), tk_output_bytes(tools.len()), count(frontier.len() / 8)")
    source = replace_once(source, "&state.types, &model, &settings, &frontier.to_vec()", "&state.types, &model, &settings, &tools, &frontier.to_vec()")
    source = replace_once(source, "fn contains_climb(", inputs[TEMPLATE].decode("utf8") + "\nfn contains_climb(")
    return source.encode("utf8"), entities


def main():
    text = MODEL_RAW.decode("utf8")
    start, end = text.index("def main():"), text.index('\n\nif __name__ == "__main__":')
    text = text[start:end]
    text = replace_once(text, '"wire": "DCL2"', '"wire": "DCL3"')
    text = replace_once(text, '"ordered actual prefix through settings; no tools or later passes; Climb unsupported before prefix"',
                        '"ordered actual prefix through complete tools metadata; stop before spawns; every Tool remains unchecked frontier for finds, wallet and interrupts; Climb unsupported"')
    text = text.replace("bootstrap-check-model-oracle:", "bootstrap-check-tools-oracle:")
    namespace = dict(globals(), arguments=MODEL.arguments)
    exec(compile(text, str(pathlib.Path(__file__).resolve()), "exec"), namespace)
    namespace["main"]()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print("bootstrap-check-tools-oracle: " + str(error), file=sys.stderr)
        sys.exit(1)
