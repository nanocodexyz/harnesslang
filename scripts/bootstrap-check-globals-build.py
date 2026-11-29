import argparse
import json
import pathlib
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOLS = ROOT / "scripts/bootstrap-check-tools-build.py"
TOOLS_PREFIX = ROOT / "compiler/check/tools-prefix.hl"
TOOLS_RAW = TOOLS.read_bytes()
namespace = {"__file__": str(TOOLS), "__name__": "globals_tools_composer"}
exec(compile(TOOLS_RAW, str(TOOLS), "exec"), namespace)
PROGRAM_PARTS = namespace["PROGRAM_PARTS"]
CHECK_PARTS = namespace["CHECK_PARTS"] + ("globals-common.hl", "globals-forks.hl", "globals-codes.hl", "globals-listings.hl", "globals-prefix.hl")
BASE, BUILDER, MODEL = namespace["BASE"], namespace["BUILDER"], namespace["MODEL"]
OLD = b"return tk_projection(events, constants, sums, variants, fields, types, model_data, settings, tools, frontier)"
NEW = b"return gl_project(tokens, offsets, events, items, constants, sums, variants, fields, types, model_data, settings, tools, frontier)"
BOUNDARY = "Any Spawn: exact original tools prefix, before spawns claims/loading. Zero Spawn: actual ordered forks/codes/listings metadata; wallet/state/events/interrupts/functions/bodies remain unchecked. Original pending frontier retained; not accepted IR."


def input_paths():
    return list(dict.fromkeys([pathlib.Path(__file__).resolve(), TOOLS, MODEL, BASE, BUILDER,
            *(ROOT / "compiler/front" / name for name in PROGRAM_PARTS),
            *(ROOT / "compiler/check" / name for name in CHECK_PARTS)]))


def compose(inputs, builder_path):
    if inputs[TOOLS] != TOOLS_RAW:
        raise ValueError("consumed tools composer changed")
    tools = namespace["namespace"]["captured_module"](TOOLS, inputs[TOOLS])
    tools["CHECK_PARTS"] = CHECK_PARTS
    if inputs[TOOLS_PREFIX].count(OLD) != 1:
        raise ValueError("guarded globals insertion absent or ambiguous")
    adapted = dict(inputs)
    adapted[TOOLS_PREFIX] = inputs[TOOLS_PREFIX].replace(OLD, NEW)
    source = tools["compose"](adapted, builder_path)
    old = b"harness check_tools_prefix\n"
    if source.count(old) != 1:
        raise ValueError("unexpected tools harness name")
    return source.replace(old, b"harness check_globals_prefix\n")


def main():
    parser = argparse.ArgumentParser(description="Compose guarded spawn-free globals metadata; source only.")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--manifest", type=pathlib.Path, required=True)
    args = parser.parse_args()
    inputs = {path: path.read_bytes() for path in input_paths()}
    base = namespace["namespace"]["captured_module"](BASE, inputs[BASE])
    outputs = [args.out.resolve(), args.manifest.resolve()]
    if len(set(outputs)) != 2 or any(path in inputs for path in outputs):
        raise ValueError("composition outputs overlap inputs or each other")
    if any(path.exists() for path in outputs):
        raise ValueError("refusing to replace composition evidence")
    base["verify"](inputs)
    source = compose(inputs, BUILDER)
    base["verify"](inputs)
    for path in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
    with outputs[0].open("xb") as stream:
        stream.write(source)
    substitutions = [dict(path=str(namespace["MODEL_PREFIX"].relative_to(ROOT)), before=namespace["OLD"].decode(), after=namespace["NEW"].decode()),
                     dict(path=str(namespace["SETTINGS"].relative_to(ROOT)), before=namespace["RESOLVE_OLD"].decode(), after=namespace["RESOLVE_NEW"].decode()),
                     dict(path=str(TOOLS_PREFIX.relative_to(ROOT)), before=OLD.decode(), after=NEW.decode())]
    manifest = dict(kind="HL spawn-free globals prefix source composition only; UNEXECUTED", source_ready_only=True,
                    passes=["climb declaration expansion unsupported", "constants", "model", "sums", "settings", "tools", "AST zero-Spawn proof", "forks", "codes", "listings"],
                    unchecked_frontier=BOUNDARY, wire="DCL4", full_checker=False, stage1_compiler=False,
                    source_admission_bytes_unchanged=131072, composition_substitutions=substitutions,
                    inputs=[base["pin"](path.relative_to(ROOT), data) for path, data in inputs.items()], output=base["pin"](outputs[0], source))
    base["verify"](inputs)
    with outputs[1].open("x", encoding="utf8") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print("bootstrap globals composition: " + str(len(source)) + " bytes; SOURCE ONLY, not executed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("bootstrap-check-globals-build: " + str(error), file=sys.stderr)
        sys.exit(1)
