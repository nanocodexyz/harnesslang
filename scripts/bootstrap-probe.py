import argparse
import hashlib
import json
import os
import pathlib
import subprocess
import sys


REFERENCE_COMMIT = "b99f5cc56955d501ccbf54234d68ff9dc17ad000"
SCHEMA_VERSION = 1
PHASE_ROOTS = {
    "parse": "src/syntax/",
    "check": "src/check/",
    "IR": "src/ir/",
    "prove": "src/prove/",
    "lower": "src/emit/wasm/lower.rs",
    "assemble": "src/emit/wasm/assemble.rs",
    "encode": "src/emit/wasm/encode.rs",
}
EXTERNAL_BUILD_INPUTS = (".cargo/config.toml", "hosts/cloudflare.mjs", "hosts/vercel.mjs",
                         "hosts/vercel-session.mjs")
COMPILER_ROOTS = ("src/syntax/", "src/check/", "src/ir/", "src/prove/", "src/emit/")
WASM_HEADER = b"\x00asm\x01\x00\x00\x00"


class InvalidInput(Exception):
    pass


class BoundExhausted(Exception):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_bytes(path, bytes_max):
    try:
        if not path.is_file():
            raise InvalidInput(f"not a regular file: {path}")
        with path.open("rb") as stream:
            data = stream.read(bytes_max + 1)
    except OSError as error:
        raise InvalidInput(f"cannot read {path}: {error.strerror}") from error
    if len(data) > bytes_max:
        raise BoundExhausted(f"file_bytes_max={bytes_max}: {path}")
    return data


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidInput(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(path, bytes_max):
    data = read_bytes(path, bytes_max)
    try:
        value = json.loads(data, object_pairs_hook=unique_object)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise InvalidInput(f"malformed JSON: {path}") from error
    if not isinstance(value, dict):
        raise InvalidInput(f"expected JSON object: {path}")
    return value, data


def keys(value, required, location):
    if not isinstance(value, dict):
        raise InvalidInput(f"expected object: {location}")
    if set(value) != set(required):
        raise InvalidInput(f"unexpected or missing fields: {location}; expected {sorted(required)}")


def relative_path(value, location):
    if not isinstance(value, str):
        raise InvalidInput(f"expected relative path: {location}")
    path = pathlib.PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts or str(path) != value:
        raise InvalidInput(f"noncanonical relative path: {location}")
    return value


def contained_file(root, value, location):
    relative_path(value, location)
    path = root / value
    if not path.resolve().is_relative_to(root.resolve()):
        raise InvalidInput(f"path leaves source root: {location}")
    if path.is_symlink():
        raise InvalidInput(f"symlink source: {location}")
    return path


def git_output(root, arguments, bytes_max):
    try:
        with subprocess.Popen(["git", "-C", str(root), *arguments], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as process:
            data = process.stdout.read(bytes_max + 1)
            if len(data) > bytes_max:
                process.kill()
                process.wait()
                raise BoundExhausted(f"git_output_bytes_max={bytes_max}")
            returncode = process.wait()
    except OSError as error:
        raise InvalidInput("git is required to verify the reference commit") from error
    if returncode != 0:
        raise InvalidInput(f"cannot read reference repository: git {' '.join(arguments)}")
    return data


def source_paths(root, commit, args):
    data = git_output(root, ["ls-tree", "-r", "--name-only", commit, "--", "src",
                             "Cargo.toml", "Cargo.lock", *EXTERNAL_BUILD_INPUTS], args.file_bytes_max)
    try:
        paths = data.decode("utf-8").splitlines()
    except UnicodeError as error:
        raise InvalidInput("non-UTF-8 reference source path") from error
    if len(paths) > args.files_max:
        raise BoundExhausted(f"files_max={args.files_max}: reference source tree")
    if not paths:
        raise InvalidInput("empty reference source tree")
    for path in paths:
        relative_path(path, "reference source")
    return sorted(paths)


def inventory(records):
    rust = [row for row in records if row["path"].endswith(".rs")]
    compiler = [row for row in rust if row["path"].startswith(COMPILER_ROOTS)]
    return {
        "retained_src_rust": {"files": len(rust), "lines": sum(row["lines"] for row in rust)},
        "compiler_rust": {"files": len(compiler), "lines": sum(row["lines"] for row in compiler)},
        "phase_rust": {
            phase: {"files": sum(row["path"].startswith(prefix) for row in rust),
                    "lines": sum(row["lines"] for row in rust if row["path"].startswith(prefix))}
            for phase, prefix in PHASE_ROOTS.items()
        },
    }


def reference_metadata(root, args):
    records = []
    for path in source_paths(root, REFERENCE_COMMIT, args):
        data = git_output(root, ["show", f"{REFERENCE_COMMIT}:{path}"], args.file_bytes_max)
        records.append({"path": path, "sha256": digest(data), "bytes": len(data),
                        "lines": data.count(b"\n")})
    assert records
    return {
        "schema_version": SCHEMA_VERSION,
        "state": "reference-pin-not-full-bootstrap",
        "reference_commit": REFERENCE_COMMIT,
        "scope": "Cargo files, .cargo/config.toml, every tracked src file and the three included host modules",
        "build_toolchain": "Rust 1.99.0 required; no compiler binary built or pinned",
        "line_unit": "newline bytes, matching wc -l",
        "rust_inventory_scope": "retained src Rust; compiler Rust is syntax/check/ir/prove/emit recursively",
        "milestone": "reference source pin only; no frozen compiler binary or full compiler build",
        "sources": records,
        "inventory": inventory(records),
    }


def current_inventory(root, args):
    source = root / "src"
    if not source.is_dir():
        raise InvalidInput("current Rust source tree is missing")
    paths = bounded_tree(source, ".rs", args)
    records = []
    for path in paths:
        relative = "src/" + path
        data = read_bytes(contained_file(root, relative, "current Rust source"), args.file_bytes_max)
        records.append({"path": relative, "lines": data.count(b"\n")})
    return inventory(records)


def bounded_tree(root, suffix, args):
    pending = [root]
    paths = []
    entries_seen = 0
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    entries_seen += 1
                    if entries_seen > args.tree_entries_max:
                        raise BoundExhausted(f"tree_entries_max={args.tree_entries_max}: {root}")
                    if entry.is_symlink():
                        raise InvalidInput(f"symlink in source tree: {entry.name}")
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(pathlib.Path(entry.path))
                    elif entry.is_file(follow_symlinks=False) and entry.name.endswith(suffix):
                        paths.append(pathlib.Path(entry.path).relative_to(root).as_posix())
                        if len(paths) > args.files_max:
                            raise BoundExhausted(f"files_max={args.files_max}: {root}")
        except OSError as error:
            raise InvalidInput(f"cannot inventory source directory: {directory}") from error
    return sorted(paths)


def module_rows(value, args):
    if not isinstance(value, list) or not value:
        raise InvalidInput("modules must be a nonempty list")
    if len(value) > args.files_max:
        raise BoundExhausted(f"files_max={args.files_max}: modules")
    paths = []
    for row in value:
        keys(row, ("path", "sha256"), "module")
        path = relative_path(row["path"], "module.path")
        if not path.endswith(".hl"):
            raise InvalidInput(f"compiler source must be .hl: {path}")
        paths.append(path)
    if sorted(set(paths)) != paths:
        raise InvalidInput("modules must have sorted, unique paths")
    return paths


def verify_sources(root, manifest_path, args):
    manifest, data = read_json(manifest_path, args.file_bytes_max)
    keys(manifest, ("schema_version", "language", "entry", "modules", "phases"), "source manifest")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != SCHEMA_VERSION:
        raise InvalidInput("unsupported source manifest schema_version")
    if manifest["language"] != "harnesslang":
        raise InvalidInput("full compiler sources must be harnesslang")
    paths = module_rows(manifest["modules"], args)
    if paths != bounded_tree(root, ".hl", args):
        raise InvalidInput("module manifest does not match every .hl file in source root")
    for row in manifest["modules"]:
        actual = read_bytes(contained_file(root, row["path"], "module"), args.file_bytes_max)
        if digest(actual) != row["sha256"]:
            raise InvalidInput(f"module hash mismatch: {row['path']}")
    keys(manifest["entry"], ("module", "handler"), "entry")
    if manifest["entry"]["module"] not in paths or manifest["entry"]["handler"] != "compile":
        raise InvalidInput("entry must name a listed full compiler module and the compile handler")
    keys(manifest["phases"], PHASE_ROOTS, "phases")
    for phase in PHASE_ROOTS:
        declaration = manifest["phases"][phase]
        keys(declaration, ("status", "modules"), f"phase {phase}")
        if declaration["status"] != "implemented":
            raise InvalidInput(f"phase not declared implemented: {phase}")
        modules = declaration["modules"]
        if not isinstance(modules, list) or not modules:
            raise InvalidInput(f"phase has no modules: {phase}")
        if len(modules) > args.files_max:
            raise BoundExhausted(f"files_max={args.files_max}: phase {phase}")
        if any(not isinstance(module, str) for module in modules):
            raise InvalidInput(f"phase module path must be text: {phase}")
        if sorted(set(modules)) != modules or not set(modules).issubset(paths):
            raise InvalidInput(f"phase modules must be sorted, unique listed modules: {phase}")
    return digest(data)


def verify_artifacts(manifest_path, stage1, stage2, source_hash, args):
    manifest, _ = read_json(manifest_path, args.file_bytes_max)
    keys(manifest, ("schema_version", "reference_commit", "source_manifest_sha256", "stage1", "stage2"),
         "artifact manifest")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != SCHEMA_VERSION:
        raise InvalidInput("unsupported artifact manifest schema_version")
    if manifest["reference_commit"] != REFERENCE_COMMIT:
        raise InvalidInput("artifact reference commit mismatch")
    if manifest["source_manifest_sha256"] != source_hash:
        raise InvalidInput("artifact source manifest hash mismatch")
    stages = []
    for name, path, producer in (("stage1", stage1, "reference-rust"), ("stage2", stage2, "stage1")):
        row = manifest[name]
        keys(row, ("sha256", "producer"), name)
        if row["producer"] != producer:
            raise InvalidInput(f"wrong declared producer: {name}")
        data = read_bytes(path, args.artifact_bytes_max)
        if not data.startswith(WASM_HEADER) or len(data) == len(WASM_HEADER):
            raise InvalidInput(f"missing WebAssembly module body: {name}")
        if row["sha256"] != digest(data):
            raise InvalidInput(f"artifact hash mismatch: {name}")
        stages.append(data)
    assert len(stages) == 2
    if stages[0] != stages[1]:
        raise InvalidInput("stage artifact bytes differ")
    return {"hashes_match": True, "bytes_equal": True, "execution_verified": False,
            "meaning": "artifact declarations and equality only, not compiler execution evidence"}


def probe(args):
    expected = reference_metadata(args.repo_root, args)
    recorded, _ = read_json(args.reference_pin, args.file_bytes_max)
    if json.dumps(recorded, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise InvalidInput("reference pin metadata differs from independently inventoried pinned Git sources")
    result = {"state": "pending", "ready": False, "reference_commit": REFERENCE_COMMIT,
              "reference_pin_verified": True, "reference_inventory": expected["inventory"],
              "current_inventory": current_inventory(args.repo_root, args), "missing": [],
              "claim": "reference pin and prerequisite audit only; not a full bootstrap or freeze milestone"}
    inputs = {"source_manifest": args.source_manifest, "stage1": args.stage1, "stage2": args.stage2,
              "artifact_manifest": args.artifact_manifest}
    result["missing"] = [name for name, path in inputs.items() if path is None]
    source_hash = None
    if args.source_manifest is not None:
        source_hash = verify_sources(args.source_root, args.source_manifest, args)
        result["source_composition_verified"] = True
        result["phase_coverage"] = "declared only; semantic completeness and entry execution unverified"
    if not result["missing"]:
        result["artifacts"] = verify_artifacts(args.artifact_manifest, args.stage1, args.stage2,
                                                source_hash, args)
    result["remaining"] = [
        "Implement one executable compiler entry covering parse/check/IR/prove/lower/assemble/encode.",
        "Record the exact complete .hl source manifest with module hashes and phase coverage.",
        "Build stage1 with the pinned Rust reference in a reproducible isolated workspace.",
        "Execute that stage1 on the identical sources to produce stage2 and compare bytes.",
        "Verify producer execution and full compiler behavior independently; this probe cannot do that.",
    ]
    result["unsupported"] = "stage execution, provenance and compiler completeness are not implemented by this probe"
    return result


def arguments():
    root = pathlib.Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Audit bootstrap prerequisites; always pending, never bootstrap evidence.")
    parser.add_argument("--repo-root", type=pathlib.Path, default=root)
    parser.add_argument("--reference-pin", type=pathlib.Path, default=root / "compiler/stage0.json")
    parser.add_argument("--source-root", type=pathlib.Path, default=root / "compiler")
    parser.add_argument("--source-manifest", type=pathlib.Path)
    parser.add_argument("--artifact-manifest", type=pathlib.Path)
    parser.add_argument("--stage1", type=pathlib.Path)
    parser.add_argument("--stage2", type=pathlib.Path)
    parser.add_argument("--file-bytes-max", type=int, default=16777216, help="caller policy per source/JSON/git output")
    parser.add_argument("--artifact-bytes-max", type=int, default=67108864, help="caller policy per wasm artifact")
    parser.add_argument("--files-max", type=int, default=4096, help="caller policy per source inventory")
    parser.add_argument("--tree-entries-max", type=int, default=16384, help="caller policy per directory walk")
    return parser.parse_args()


def main():
    args = arguments()
    try:
        for name in ("file_bytes_max", "artifact_bytes_max", "files_max", "tree_entries_max"):
            if getattr(args, name) <= 0:
                raise InvalidInput(f"{name} must be positive")
        result = probe(args)
        code = 1
    except InvalidInput as error:
        result, code = {"state": "invalid-input", "ready": False, "error": str(error)}, 2
    except BoundExhausted as error:
        result, code = {"state": "bound-exhausted", "ready": False, "error": str(error)}, 3
    print(json.dumps(result, sort_keys=True, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
