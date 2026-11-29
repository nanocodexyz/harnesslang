import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODEL = ROOT / "scripts/bootstrap-check-model-build.py"
MODEL_PREFIX = ROOT / "compiler/check/model-prefix.hl"
SETTINGS = ROOT / "compiler/check/settings.hl"
MODEL_RAW = MODEL.read_bytes()
namespace = {"__file__": str(MODEL), "__name__": "tools_model_composer"}
exec(compile(MODEL_RAW, str(MODEL), "exec"), namespace)
PROGRAM_PARTS = namespace["PROGRAM_PARTS"]
CHECK_PARTS = namespace["CHECK_PARTS"] + ("tools-support.hl", "tools.hl", "tools-prefix.hl")
BASE = namespace["BASE"]
BUILDER = namespace["BUILDER"]
OLD = b"return cm_projection(events, constants, sums, variants, fields, types, checked_model, settings, frontier)"
NEW = b"return tk_project(tokens, offsets, events, items, constants, sums, variants, fields, types, checked_model, settings, frontier)"
RESOLVE_OLD = b"  let declared = ck_word(model_data, 4 * pg_word_bytes)\n"
RESOLVE_NEW = b"  if len(model_data) == 0 { return ck_resolve(tokens, offsets, constants, sums, arena) }\n" + RESOLVE_OLD


def input_paths():
    return [pathlib.Path(__file__).resolve(), MODEL, BASE, BUILDER,
            *(ROOT / "compiler/front" / name for name in PROGRAM_PARTS),
            *(ROOT / "compiler/check" / name for name in CHECK_PARTS)]


def compose(inputs, builder_path):
    if inputs[MODEL] != MODEL_RAW:
        raise ValueError("consumed model composer changed")
    model = namespace["captured_module"](MODEL, inputs[MODEL])
    model["CHECK_PARTS"] = CHECK_PARTS
    if inputs[MODEL_PREFIX].count(OLD) != 1:
        raise ValueError("tools pass insertion is absent or ambiguous")
    adapted = dict(inputs)
    adapted[MODEL_PREFIX] = inputs[MODEL_PREFIX].replace(OLD, NEW)
    if inputs[SETTINGS].count(RESOLVE_OLD) != 1:
        raise ValueError("model-free tool resolver insertion is absent or ambiguous")
    adapted[SETTINGS] = inputs[SETTINGS].replace(RESOLVE_OLD, RESOLVE_NEW)
    source = model["compose"](adapted, builder_path)
    old = b"harness check_model_prefix\n"
    if source.count(old) != 1:
        raise ValueError("unexpected model harness name")
    return source.replace(old, b"harness check_tools_prefix\n")


def main():
    parser = argparse.ArgumentParser(description="Compose the ordered prefix through tool declarations; no compiler executes.")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--manifest", type=pathlib.Path, required=True)
    args = parser.parse_args()
    inputs = {path: path.read_bytes() for path in input_paths()}
    base = namespace["captured_module"](BASE, inputs[BASE])
    outputs = [args.out.resolve(), args.manifest.resolve()]
    if len(set(outputs)) != 2 or any(path in inputs for path in outputs):
        raise ValueError("composition outputs overlap each other or an input")
    for path in outputs:
        if path.exists():
            raise ValueError("refusing to replace composition evidence: " + str(path))
    base["verify"](inputs)
    source = compose(inputs, BUILDER)
    base["verify"](inputs)
    for path in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
    with outputs[0].open("xb") as stream:
        stream.write(source)
    manifest = {"kind": "HL tools declaration prefix source composition only; no checker execution", "source_ready_only": True,
                "passes": ["climb::reserved (Climb expansion unsupported)", "constants", "model", "sums", "settings", "tools"],
                "unchecked_frontier": "every Tool and all later items; tool finds, listing collision, paid wallet and interrupt resolution remain pending",
                "composition_substitutions": [{"path": str(MODEL_PREFIX.relative_to(ROOT)), "before": OLD.decode(), "after": NEW.decode()},
                                              {"path": str(SETTINGS.relative_to(ROOT)), "before": RESOLVE_OLD.decode(), "after": RESOLVE_NEW.decode()}],
                "wire": "DCL3", "full_checker": False, "stage1_compiler": False,
                "source_admission_bytes_unchanged": 131072,
                "inputs": [base["pin"](path.relative_to(ROOT), data) for path, data in inputs.items()],
                "output": base["pin"](outputs[0], source)}
    base["verify"](inputs)
    with outputs[1].open("x", encoding="utf8") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print("bootstrap tools prefix composition: " + str(len(source)) + " bytes; SOURCE ONLY, not executed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("bootstrap-check-tools-build: " + str(error), file=sys.stderr)
        sys.exit(1)
