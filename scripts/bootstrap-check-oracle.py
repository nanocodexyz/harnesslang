import argparse
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
READ_BYTES_MAX = 1048576
COMPILE_SECONDS_MAX = 120
FUNCTIONS = ("claim", "constants", "bound", "declared_reply", "builtin_sums", "declared_interruptible",
             "declared_window", "window", "notice", "blob_bound", "blobs", "sums", "register", "reply_shape",
             "reply_field", "quoted", "tagged_variants", "text_values", "contained", "acyclic", "resolve")
TEMPLATE = ROOT / "scripts/bootstrap-check-oracle.rs"
CHECK = ROOT / "src/check/mod.rs"
CLIMB = ROOT / "src/check/climb.rs"
PROGRAM_ORACLE = ROOT / "scripts/bootstrap-program-oracle.rs"
RLIB = ROOT / "target/release/libharnesslang.rlib"


def pin(path):
    path = path.resolve()
    state = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        chunks_max = path.stat().st_size // READ_BYTES_MAX + 1
        for _ in range(chunks_max):
            chunk = stream.read(READ_BYTES_MAX)
            if not chunk:
                break
            state.update(chunk)
            size += len(chunk)
        if stream.read(1):
            raise ValueError("file grew while pinning: " + str(path))
    return {"path": str(path), "bytes": size, "sha256": state.hexdigest()}


def verify(pins):
    for value in pins:
        if pin(pathlib.Path(value["path"])) != value:
            raise ValueError("oracle input changed: " + value["path"])


def extract(text, pattern, label, path, entities):
    found = list(re.finditer(pattern, text, re.M | re.S))
    if len(found) != 1:
        raise ValueError("missing or ambiguous source extraction: " + label)
    match = found[0]
    raw = match.group().encode("utf8")
    start = len(text[:match.start()].encode("utf8"))
    entities.append({"name": label, "path": str(path.relative_to(ROOT)), "start": start,
                     "end": start + len(raw), "lines": raw.count(b"\n") + 1,
                     "sha256": hashlib.sha256(raw).hexdigest()})
    return match.group()


def function(text, name, path, entities):
    return extract(text, r"^(?:pub )?fn " + re.escape(name) + r"\b[^\n]*.*?^}", name, path, entities)


def generate(inputs):
    check = inputs[CHECK].decode("utf8")
    climb = inputs[CLIMB].decode("utf8")
    program = inputs[PROGRAM_ORACLE].decode("utf8")
    entities = []
    parts = ["use std::collections::{BTreeMap, BTreeSet};",
             "use crate::ir::{self, Bound, Sum, SumKind, Type, Variant};",
             "use crate::syntax::ast::{self, Item, TypeBody, TypeExpr, Name};",
             "use crate::syntax::{Diagnostic, Position};"]
    parts.append(extract(check, r"^pub const BUILTIN_TYPES:.*?(?=^pub const DENY:)", "builtin constants", CHECK, entities))
    parts.append(extract(check, r"^pub const WILDCARD:[^\n]*", "wildcard", CHECK, entities))
    prefix = extract(climb, r"^pub const PREFIX:[^\n]*", "climb prefix", CLIMB, entities)
    parts.extend(["mod climb {\n" + prefix + "\n}", "use climb::PREFIX;"])
    parts.append(extract(check, r"^pub struct Globals \{.*?^}", "Globals", CHECK, entities))
    parts.append(extract(check, r"^type Checked<T>[^\n]*", "Checked", CHECK, entities))
    parts.append(function(check, "error", CHECK, entities))
    parts.extend(function(check, name, CHECK, entities) for name in FUNCTIONS)
    parts.append(function(climb, "reserved", CLIMB, entities))
    initialization = extract(check, r"^    let mut program = ir::Program \{.*?^    let mut values: BTreeMap<String, Position> = BTreeMap::new\(\);",
                             "actual check initializers", CHECK, entities)
    constants = extract(check, r"^    constants\(source, &mut program, &mut globals, &mut values\)\?;", "constant pass call", CHECK, entities)
    sums = extract(check, r"^    sums\(source, &mut program, &mut globals\)\?;", "sum pass call", CHECK, entities)
    parts.append("pub fn foundation(source: &ast::Program) -> Checked<ir::Program> {\n    reserved(source)?;\n" +
                 initialization + "\n" + constants + "\n" + sums + "\n    Ok(program)\n}")
    source = inputs[TEMPLATE].decode("utf8")
    marker = '    include!(env!("HL_CHECK_ACTUAL"));'
    if source.count(marker) != 1:
        raise ValueError("oracle source marker absent or ambiguous")
    source = source.replace(marker, "\n".join(parts))
    tokens = function(program, "token_stream", PROGRAM_ORACLE, entities)
    token_constants = "const TOKEN_BYTES_PER_SOURCE_BYTE: usize = 21;\nconst TOKEN_HEADER_BYTES_POLICY: usize = 13;\n"
    return (source + "\n" + token_constants + tokens + "\n").encode("utf8"), entities


def rust_sources():
    return sorted([ROOT / "Cargo.toml", ROOT / "Cargo.lock", *(ROOT / "src").rglob("*.rs")])


def build(args, source, inputs):
    if args.rustc is None:
        raise ValueError("--oracle requires --rustc naming an actual compiler executable")
    rustc = args.rustc.resolve()
    sysroot = rustc.parent.parent
    if not rustc.is_file() or not (sysroot / "lib/rustlib").is_dir():
        raise ValueError("--rustc must name the actual toolchain binary, not a rustup shim")
    tool_files = [rustc, *sorted((sysroot / "lib").rglob("*.rlib")), *sorted((sysroot / "lib").rglob("*.so*"))]
    tools = [pin(path) for path in sorted({value.resolve() for value in tool_files})]
    executable = args.oracle.resolve()
    if executable.exists() or executable == args.out.resolve():
        raise ValueError("refusing to replace oracle output")
    executable.parent.mkdir(parents=True, exist_ok=True)
    command = [str(rustc), "--edition=2024", "-O", "--sysroot", str(sysroot), "--extern", "harnesslang=" + str(RLIB),
               str(args.out.resolve()), "-o", str(executable)]
    verify(inputs + tools + [source])
    environment = dict(os.environ, SHIPPY_REMOTE_BUILD="0")
    result = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=COMPILE_SECONDS_MAX, env=environment)
    stdout = pathlib.Path(str(executable) + ".build.stdout")
    stderr = pathlib.Path(str(executable) + ".build.stderr")
    with stdout.open("xb") as stream:
        stream.write(result.stdout)
    with stderr.open("xb") as stream:
        stream.write(result.stderr)
    verify(inputs + tools + [source])
    record = {"command": command, "returncode": result.returncode, "tools": tools,
              "stdout": pin(stdout), "stderr": pin(stderr), "seconds_max": COMPILE_SECONDS_MAX,
              "executable": pin(executable) if result.returncode == 0 else None}
    return record


def arguments():
    parser = argparse.ArgumentParser(description="Extract unchanged actual Rust declaration helpers and link actual IR; compilation is explicit.")
    for name in ("out", "manifest"):
        parser.add_argument("--" + name, type=pathlib.Path, required=True)
    parser.add_argument("--oracle", type=pathlib.Path)
    parser.add_argument("--rustc", type=pathlib.Path)
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.manifest = args.manifest.resolve()
    return args


def main():
    args = arguments()
    paths = [pathlib.Path(__file__).resolve(), TEMPLATE, CHECK, CLIMB, PROGRAM_ORACLE]
    inputs = {path: path.read_bytes() for path in paths}
    consumed = {path: {"path": str(path), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for path, raw in inputs.items()}
    pins = [consumed[path] if path in consumed else pin(path)
            for path in sorted(set(paths + rust_sources() + [RLIB]))]
    if args.out == args.manifest or any(str(path) in {value["path"] for value in pins} for path in (args.out, args.manifest)):
        raise ValueError("oracle outputs overlap inputs or each other")
    outputs = [args.out, args.manifest]
    if args.oracle is not None:
        executable = args.oracle.resolve()
        outputs.extend([executable, pathlib.Path(str(executable) + ".build.stdout"),
                        pathlib.Path(str(executable) + ".build.stderr")])
    if len(set(outputs)) != len(outputs):
        raise ValueError("oracle outputs overlap each other")
    for path in outputs:
        if str(path) in {value["path"] for value in pins}:
            raise ValueError("oracle output overlaps an input")
    for path in outputs:
        if path.exists():
            raise ValueError("refusing to replace source-generation evidence: " + str(path))
    verify(pins)
    for path, raw in inputs.items():
        if raw != path.read_bytes():
            raise ValueError("consumed oracle source changed: " + str(path))
    source, entities = generate(inputs)
    verify(pins)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("xb") as stream:
        stream.write(source)
    generated = pin(args.out)
    built = build(args, generated, pins) if args.oracle is not None else None
    verify(pins + [generated])
    manifest = {"kind": "actual Rust declaration prefix oracle", "wire": "DCL1", "source_ready_only": built is None,
                "boundary": "Const and Type only; unsupported before semantics; no model synthesis",
                "passes": ["climb::reserved", "constants", "sums"], "extracted_entities": entities,
                "inputs": pins, "generated": generated, "oracle_build": built, "full_checker": False,
                "rlib": pin(RLIB), "rlib_provenance": "existing reference artifact pinned; not rebuilt or source-build-attested here"}
    with args.manifest.open("x") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    if built is not None and built["returncode"] != 0:
        raise ValueError("oracle compilation failed; preserved build evidence")
    print("bootstrap-check-oracle: extracted " + str(len(entities)) + " actual entities; " + ("compiled" if built else "SOURCE ONLY"))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print("bootstrap-check-oracle: " + str(error), file=sys.stderr)
        sys.exit(1)
