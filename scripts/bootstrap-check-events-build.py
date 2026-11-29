import argparse
import json
import pathlib
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
GLOBALS = ROOT / "scripts/bootstrap-check-globals-build.py"
GLOBALS_RAW = GLOBALS.read_bytes()
namespace = {"__file__": str(GLOBALS), "__name__": "events_globals_composer"}
exec(compile(GLOBALS_RAW, str(GLOBALS), "exec"), namespace)
PROGRAM_PARTS = namespace["PROGRAM_PARTS"]
CHECK_PARTS = namespace["CHECK_PARTS"] + ("context-common.hl", "context-wallet.hl", "context-state.hl", "context-events.hl", "context-interrupts.hl", "context-prefix.hl")
BASE, BUILDER = namespace["BASE"], namespace["BUILDER"]
GLOBALS_PREFIX = ROOT / "compiler/check/globals-prefix.hl"
MODEL_PREFIX = ROOT / "compiler/check/model-prefix.hl"
OLD = b"return gl_projection(base, forks, codes, listings, finds)"
NEW = b"return cx_project(tokens, offsets, events, items, constants, sums, variants, fields, types, model_data, tools, forks, seen, codes, listings, finds, base)"
STATUS_OLD = b"        ck_passed(projection) => {\n          match cm_frontier(events, items) {"
STATUS_NEW = b"        ck_passed(projection) => {\n          match cx_frontier(events, items) {"
BOUNDARY = "Any Spawn stops at unchanged tools prefix. Zero Spawn: ordered forks/codes/listings/wallet/state/events/interrupts metadata. Functions/invariants/hooks/handlers and all later validation remain unchecked; never accepted IR. Climb unsupported."


def input_paths():
    return list(dict.fromkeys([pathlib.Path(__file__).resolve(), GLOBALS, *namespace["input_paths"](),
                              *(ROOT / "compiler/check" / name for name in CHECK_PARTS)]))


def compose(inputs, builder_path):
    if inputs[GLOBALS] != GLOBALS_RAW:
        raise ValueError("consumed globals composer changed")
    captured = namespace["namespace"]["namespace"]["captured_module"](GLOBALS, inputs[GLOBALS])
    captured["CHECK_PARTS"] = CHECK_PARTS
    adapted = dict(inputs)
    for path, before, after in ((GLOBALS_PREFIX, OLD, NEW), (MODEL_PREFIX, STATUS_OLD, STATUS_NEW)):
        if inputs[path].count(before) != 1:
            raise ValueError("events composition insertion absent or ambiguous: " + str(path))
        adapted[path] = inputs[path].replace(before, after)
    source = captured["compose"](adapted, builder_path)
    old = b"harness check_globals_prefix\n"
    if source.count(old) != 1:
        raise ValueError("unexpected globals harness name")
    return source.replace(old, b"harness check_events_prefix\n")


def main():
    parser = argparse.ArgumentParser(description="Compose ordered wallet/state/events/interrupts metadata; source only.")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--manifest", type=pathlib.Path, required=True)
    args = parser.parse_args()
    inputs = {path: path.read_bytes() for path in input_paths()}
    base = namespace["namespace"]["namespace"]["captured_module"](BASE, inputs[BASE])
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
    substitutions = [dict(path=str(path.relative_to(ROOT)), before=before.decode(), after=after.decode())
                     for path, before, after in ((namespace["namespace"]["MODEL_PREFIX"], namespace["namespace"]["OLD"], namespace["namespace"]["NEW"]),
                                                 (namespace["namespace"]["SETTINGS"], namespace["namespace"]["RESOLVE_OLD"], namespace["namespace"]["RESOLVE_NEW"]),
                                                 (namespace["TOOLS_PREFIX"], namespace["OLD"], namespace["NEW"]),
                                                 (GLOBALS_PREFIX, OLD, NEW), (MODEL_PREFIX, STATUS_OLD, STATUS_NEW))]
    manifest = dict(kind="HL ordered events prefix source composition only; UNEXECUTED", source_ready_only=True,
                    passes=["Climb unsupported", "constants", "model", "sums", "settings", "tools", "zero-Spawn AST proof", "forks", "codes", "listings", "wallet", "state", "events", "interrupts"],
                    unchecked_frontier=BOUNDARY, wire="DCL5", full_checker=False, stage1_compiler=False,
                    source_admission_bytes_unchanged=131072, composition_substitutions=substitutions,
                    inputs=[base["pin"](path.relative_to(ROOT), data) for path, data in inputs.items()], output=base["pin"](outputs[0], source))
    base["verify"](inputs)
    with outputs[1].open("x", encoding="utf8") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print("bootstrap events composition: " + str(len(source)) + " bytes; SOURCE ONLY, not executed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("bootstrap-check-events-build: " + str(error), file=sys.stderr)
        sys.exit(1)
