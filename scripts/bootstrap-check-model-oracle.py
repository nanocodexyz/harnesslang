import argparse
import hashlib
import importlib.util
import json
import pathlib
import re
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE_PATH = ROOT / "scripts/bootstrap-check-oracle.py"
BASE_RAW = BASE_PATH.read_bytes()
spec = importlib.util.spec_from_file_location("model_oracle_foundation", BASE_PATH)
BASE = importlib.util.module_from_spec(spec)
exec(compile(BASE_RAW, str(BASE_PATH), "exec"), BASE.__dict__)
pin, verify, rust_sources = BASE.pin, BASE.verify, BASE.rust_sources
CHECK, CLIMB, PROGRAM_ORACLE, RLIB = BASE.CHECK, BASE.CLIMB, BASE.PROGRAM_ORACLE, BASE.RLIB
TEMPLATE = ROOT / "scripts/bootstrap-check-model-oracle.rs"
PASSES = ["climb::reserved", "constants", "model", "sums", "settings"]
KIND = "actual Rust model prefix oracle"
FUNCTIONS = ("model", "settings", "wire_settings", "wire_reply", "params", "no_blob", "default_value")


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("model adapter anchor absent or ambiguous: " + old)
    return text.replace(old, new)


def source_paths():
    return [pathlib.Path(__file__).resolve(), TEMPLATE, pathlib.Path(BASE.__file__), BASE.TEMPLATE,
            CHECK, CLIMB, PROGRAM_ORACLE]


def generate(inputs):
    if inputs[BASE_PATH] != BASE_RAW:
        raise ValueError("consumed foundation oracle adapter changed")
    original, entities = BASE.generate(inputs)
    original = original.decode("utf8")
    check = inputs[CHECK].decode("utf8")
    actual = BASE.extract(original, r"(?<=mod actual {\n).*?(?=\n}\n\nconst SOURCE_BYTES_MAX)",
                          "foundation extraction adapter", BASE.TEMPLATE, [])
    actual = replace_once(actual, "\n    sums(source, &mut program, &mut globals)?;",
                          "\n    model(source, &mut program, &mut globals, &mut values)?;\n    sums(source, &mut program, &mut globals)?;\n    settings(source, &mut program, &globals)?;")
    actual += "\n" + "\n".join(BASE.function(check, name, CHECK, entities) for name in FUNCTIONS)
    for name in ("model", "settings"):
        BASE.extract(check, r"^    " + name + r"\(source, [^\n]*", name + " pass call", CHECK, entities)
    template = inputs[BASE.TEMPLATE].decode("utf8")
    shared = template[template.index("const SOURCE_BYTES_MAX"):template.index("    fn variant_names")]
    shared += "}\n"
    program = inputs[PROGRAM_ORACLE].decode("utf8")
    BASE.extract(program, r"^    fn climb\([^\n]*.*?^    }", "actual ASTClimb event projection", PROGRAM_ORACLE, entities)
    climb = re.findall(r"fn climb\([^\n]*.*?self.fields\(\s*(\d+),", program, re.S)
    if climb != ["117"]:
        raise ValueError("actual ASTClimb event kind differs from parser contract")
    source = inputs[TEMPLATE].decode("utf8")
    for marker, value in (("HL_CHECK_ACTUAL", actual), ("HL_MODEL_SHARED", shared)):
        source = replace_once(source, 'include!(env!("' + marker + '"));', value)
    source += "\n" + BASE.function(template, "main", BASE.TEMPLATE, [])
    source += "\nconst TOKEN_BYTES_PER_SOURCE_BYTE: usize = 21;\nconst TOKEN_HEADER_BYTES_POLICY: usize = 13;\n"
    source += BASE.function(program, "token_stream", PROGRAM_ORACLE, entities) + "\n"
    return source.encode("utf8"), entities


def arguments():
    parser = argparse.ArgumentParser(description="Extract unchanged actual Rust prefix through settings; compilation requires an explicit later grant.")
    for name in ("out", "manifest"):
        parser.add_argument("--" + name, type=pathlib.Path, required=True)
    parser.add_argument("--oracle", type=pathlib.Path)
    parser.add_argument("--rustc", type=pathlib.Path)
    args = parser.parse_args()
    args.out, args.manifest = args.out.resolve(), args.manifest.resolve()
    return args


def main():
    args = arguments()
    inputs = {path: path.read_bytes() for path in source_paths()}
    paths = sorted(set(source_paths() + rust_sources() + ([RLIB] if RLIB.exists() else [])))
    consumed = {path: {"path": str(path), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for path, raw in inputs.items()}
    pins = [consumed[path] if path in consumed else pin(path) for path in paths]
    outputs = [args.out, args.manifest]
    if args.oracle is not None:
        executable = args.oracle.resolve()
        outputs += [executable, pathlib.Path(str(executable) + ".build.stdout"), pathlib.Path(str(executable) + ".build.stderr")]
    if len(set(outputs)) != len(outputs) or set(outputs) & set(paths):
        raise ValueError("oracle outputs overlap inputs or each other")
    for path in outputs:
        if path.exists():
            raise ValueError("refusing to replace oracle evidence: " + str(path))
    verify(pins)
    source, entities = generate(inputs)
    verify(pins)
    for path, raw in inputs.items():
        if path.read_bytes() != raw:
            raise ValueError("consumed source changed: " + str(path))
    for path in (args.out, args.manifest):
        path.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("xb") as stream:
        stream.write(source)
    generated = pin(args.out)
    built = BASE.build(args, generated, pins) if args.oracle is not None else None
    verify(pins + [generated])
    manifest = {"kind": KIND, "wire": "DCL2", "source_ready_only": built is None,
                "passes": PASSES, "boundary": "ordered actual prefix through settings; no tools or later passes; Climb unsupported before prefix",
                "full_checker": False, "extracted_entities": entities, "inputs": pins,
                "generated": generated, "oracle_build": built,
                "rlib": pin(RLIB) if RLIB.exists() else None,
                "rlib_provenance": "actual public IR; existing artifact is pinned if present, never source-build-attested here"}
    with args.manifest.open("x") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    if built is not None and built["returncode"] != 0:
        raise ValueError("oracle compilation failed; build evidence retained")
    print("bootstrap-check-model-oracle: " + str(len(entities)) + " extracted entities; " + ("compiled" if built else "SOURCE ONLY"))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print("bootstrap-check-model-oracle: " + str(error), file=sys.stderr)
        sys.exit(1)
