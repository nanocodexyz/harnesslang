import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROGRAM_PARTS = ("parse-expr.hl", "parse-type.hl", "parse-common.hl", "parse-stmt.hl", "parse-program.hl")
CHECK_PARTS = ("common.hl", "type.hl", "declare.hl", "model-support.hl", "model-tables.hl",
               "model-prefix.hl", "model.hl", "model-builtins.hl", "settings.hl")
BASE = ROOT / "scripts/bootstrap-check-build.py"
BUILDER = ROOT / "scripts/bootstrap-program-build.py"


def captured_module(path, raw):
    namespace = {"__file__": str(path), "__name__": "model_prefix_source"}
    exec(compile(raw, str(path), "exec"), namespace)
    return namespace


def compose(inputs, builder_path):
    base = captured_module(BASE, inputs[BASE])
    base["CHECK_PARTS"] = CHECK_PARTS
    handlers = base["handlers"]()
    if handlers.count("ck_check(input)") != 2:
        raise ValueError("unexpected declaration entry handlers")
    base["handlers"] = lambda: handlers.replace("ck_check(input)", "cm_check(input)")
    source = base["compose"](inputs, builder_path)
    old = b"harness check_declarations\n"
    if source.count(old) != 1:
        raise ValueError("unexpected declaration harness name")
    return source.replace(old, b"harness check_model_prefix\n")


def input_paths():
    return [pathlib.Path(__file__).resolve(), BASE, BUILDER,
            *(ROOT / "compiler/front" / name for name in PROGRAM_PARTS),
            *(ROOT / "compiler/check" / name for name in CHECK_PARTS)]


def main():
    parser = argparse.ArgumentParser(description="Compose the ordered model declaration prefix without executing a compiler.")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--manifest", type=pathlib.Path, required=True)
    args = parser.parse_args()
    inputs = {path: path.read_bytes() for path in input_paths()}
    base = captured_module(BASE, inputs[BASE])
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
    manifest = {"kind": "HL model prefix source composition only; no checker execution", "source_ready_only": True,
                "passes": ["climb::reserved (no climb lowering)", "constants", "model", "sums", "settings"],
                "unchecked_frontier": "all items except Const/Type/Model, plus Model with pending interrupt resolution; prefix metadata is not accepted IR",
                "climb_declaration_expansion": "explicit unsupported; no prefix execution",
                "wire": "DCL2; pf prefix uses same three-byte result header budget as ok",
                "full_checker": False, "stage1_compiler": False,
                "source_admission_bytes_unchanged": 131072,
                "inputs": [base["pin"](path.relative_to(ROOT), data) for path, data in inputs.items()],
                "output": base["pin"](outputs[0], source)}
    base["verify"](inputs)
    with outputs[1].open("x", encoding="utf8") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print("bootstrap model prefix composition: " + str(len(source)) + " bytes; SOURCE ONLY, not executed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("bootstrap-check-model-build: " + str(error), file=sys.stderr)
        sys.exit(1)
