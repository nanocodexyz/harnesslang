import argparse
import hashlib
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROGRAM_PARTS = ("parse-expr.hl", "parse-type.hl", "parse-common.hl", "parse-stmt.hl", "parse-program.hl")
CHECK_PARTS = ("common.hl", "type.hl", "declare.hl")


def pin(path, data):
    return {"path": str(path), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def verify(inputs):
    for path, data in inputs.items():
        if path.read_bytes() != data:
            raise ValueError("composition input changed: " + str(path))


def load_builder(path, data):
    namespace = {"__file__": str(path), "__name__": "bootstrap_program_source"}
    exec(compile(data, str(path), "exec"), namespace)
    return namespace


def handlers():
    return '''
on check(input: text) -> text { return ck_check(input) }

on compile(input_path: text, output_path: text) -> text {
  match read_file(input_path) {
    ok(input) => {
      let result = ck_check(input)
      match write_bytes(output_path, pg_result_hex(result)) {
        ok(written) => { return written }
        failed(error) => { return error }
      }
    }
    failed(error) => { return error }
  }
}
'''


def compose(inputs, builder_path):
    builder = load_builder(builder_path, inputs[builder_path])
    program = [inputs[ROOT / "compiler/front" / name].decode("utf8") for name in PROGRAM_PARTS]
    checker = [inputs[ROOT / "compiler/check" / name].decode("utf8") for name in CHECK_PARTS]
    entry = builder["entry_source"]().split("\non parse(", 1)[0]
    parts = ["harness check_declarations\n", "const pg_result_bytes_max: u64 = 268437507\n",
             builder["expression_source"](program[0]), builder["type_source"](program[1]),
             *program[2:], entry, *checker]
    source = "\n".join(parts)
    for alias in ("ex_tokens_bytes_max", "ty_tokens_bytes_max"):
        source = builder["replace_once"](source, "const " + alias + ": u64 = 2752525\n", "")
        source = builder["re"].sub(r"\b" + alias + r"\b", "pg_tokens_bytes_max", source)
    return (builder["ordered_functions"](source) + handlers()).encode("utf8")


def main():
    parser = argparse.ArgumentParser(description="Compose the model-free declaration checker from existing HL parser fragments; no compiler is executed.")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--manifest", type=pathlib.Path, required=True)
    args = parser.parse_args()
    builder_path = ROOT / "scripts/bootstrap-program-build.py"
    paths = [pathlib.Path(__file__).resolve(), builder_path,
             *(ROOT / "compiler/front" / name for name in PROGRAM_PARTS),
             *(ROOT / "compiler/check" / name for name in CHECK_PARTS)]
    inputs = {path: path.read_bytes() for path in paths}
    outputs = [args.out.resolve(), args.manifest.resolve()]
    if outputs[0] == outputs[1] or any(path in inputs for path in outputs):
        raise ValueError("composition output overlaps another input or output")
    for path in outputs:
        if path.exists():
            raise ValueError("refusing to replace composition output: " + str(path))
    verify(inputs)
    source = compose(inputs, builder_path)
    verify(inputs)
    for path in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
    with outputs[0].open("xb") as stream:
        stream.write(source)
    manifest = {"kind": "HL source composition only; no checker execution", "source_ready_only": True,
                "boundary": "Const and Type items only; other top-level items explicitly unsupported",
                "parser": "existing HL parser executes internally before declaration semantics",
                "full_checker": False, "stage1_compiler": False,
                "source_admission_bytes_unchanged": 131072,
                "inputs": [pin(path.relative_to(ROOT), data) for path, data in inputs.items()],
                "output": pin(outputs[0], source)}
    verify(inputs)
    with outputs[1].open("x", encoding="utf8") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print("bootstrap checker source composition: " + str(len(source)) + " bytes; not executed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("bootstrap-check-build: " + str(error), file=sys.stderr)
        sys.exit(1)
