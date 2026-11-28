import argparse
import copy
import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile


PHASES = ("parse", "check", "IR", "prove", "lower", "assemble", "encode")
REFERENCE_COMMIT = "b99f5cc56955d501ccbf54234d68ff9dc17ad000"
PENDING = 1
INVALID_INPUT = 2
BOUND_EXHAUSTED = 3


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    data = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
    path.write_bytes(data)
    assert path.read_bytes() == data
    return digest(data)


def invoke(probe, arguments, expected, label, timeout_seconds):
    result = subprocess.run([sys.executable, "-B", str(probe), *map(str, arguments)],
                            capture_output=True, text=True, timeout=timeout_seconds)
    if result.returncode != expected:
        raise AssertionError(f"{label}: exit {result.returncode}, expected {expected}: {result.stdout} {result.stderr}")
    output = json.loads(result.stdout)
    assert output["ready"] is False, label
    assert output["state"] in ("pending", "invalid-input", "bound-exhausted"), label
    print(f"bootstrap drill: {label}: rejected readiness ({output['state']})")
    return output


def fixture(root):
    source_root = root / "sources"
    source_root.mkdir()
    module = source_root / "placeholder.hl"
    module.write_text("not a compiler\n", encoding="utf-8")
    source = {"schema_version": 1, "language": "harnesslang",
              "entry": {"module": module.name, "handler": "compile"},
              "modules": [{"path": module.name, "sha256": digest(module.read_bytes())}],
              "phases": {phase: {"status": "implemented", "modules": [module.name]} for phase in PHASES}}
    source_path = root / "source.json"
    source_hash = write_json(source_path, source)
    placeholder = b"\x00asm\x01\x00\x00\x00\x00\x01\x00"
    stage_paths = [root / "left-placeholder.wasm", root / "right-placeholder.wasm"]
    for path in stage_paths:
        path.write_bytes(placeholder)
    artifacts = {"schema_version": 1, "reference_commit": REFERENCE_COMMIT,
                 "source_manifest_sha256": source_hash,
                 "stage1": {"sha256": digest(placeholder), "producer": "reference-rust"},
                 "stage2": {"sha256": digest(placeholder), "producer": "stage1"}}
    artifact_path = root / "artifacts.json"
    write_json(artifact_path, artifacts)
    options = ["--source-root", source_root, "--source-manifest", source_path,
               "--artifact-manifest", artifact_path, "--stage1", stage_paths[0], "--stage2", stage_paths[1]]
    return source, source_path, artifacts, artifact_path, stage_paths, module, options


def source_mutations(source):
    mutations = []
    for phase in PHASES:
        changed = copy.deepcopy(source)
        del changed["phases"][phase]
        mutations.append((f"missing-phase-{phase}", changed))
    for label, key, value in (("wrong-language", "language", "rust"),
                              ("wrong-schema", "schema_version", 2),
                              ("boolean-schema", "schema_version", True),
                              ("missing-modules", "modules", [])):
        changed = copy.deepcopy(source)
        changed[key] = value
        mutations.append((label, changed))
    changed = copy.deepcopy(source)
    changed["entry"]["module"] = "absent.hl"
    mutations.append(("missing-compiler-entry-module", changed))
    changed = copy.deepcopy(source)
    changed["entry"]["handler"] = "encode"
    mutations.append(("component-handler-is-not-compile", changed))
    changed = copy.deepcopy(source)
    changed["modules"][0]["sha256"] = "0" * 64
    mutations.append(("module-hash-mismatch", changed))
    changed = copy.deepcopy(source)
    changed["modules"][0]["path"] = "../placeholder.hl"
    mutations.append(("module-path-outside-root", changed))
    changed = copy.deepcopy(source)
    changed["modules"].append(copy.deepcopy(changed["modules"][0]))
    mutations.append(("duplicate-module", changed))
    changed = copy.deepcopy(source)
    changed["phases"]["check"]["modules"] = ["absent.hl"]
    mutations.append(("phase-uses-absent-module", changed))
    changed = copy.deepcopy(source)
    changed["phases"]["prove"]["status"] = "pending"
    mutations.append(("phase-not-implemented", changed))
    return mutations


def artifact_mutations(artifacts):
    mutations = []
    for label, key, value in (("artifact-wrong-reference", "reference_commit", "0" * 40),
                              ("artifact-wrong-sources", "source_manifest_sha256", "0" * 64),
                              ("artifact-wrong-schema", "schema_version", 2)):
        changed = copy.deepcopy(artifacts)
        changed[key] = value
        mutations.append((label, changed))
    for stage in ("stage1", "stage2"):
        changed = copy.deepcopy(artifacts)
        changed[stage]["sha256"] = "0" * 64
        mutations.append((f"{stage}-hash-mismatch", changed))
        changed = copy.deepcopy(artifacts)
        changed[stage]["producer"] = "encode-component"
        mutations.append((f"{stage}-component-producer", changed))
    return mutations


def drill(root, probe, timeout_seconds):
    def run(options, expected, label):
        return invoke(probe, options, expected, label, timeout_seconds)

    default = run([], PENDING, "default-missing-full-compiler-and-artifacts")
    assert set(default["missing"]) == {"source_manifest", "stage1", "stage2", "artifact_manifest"}
    pin_path = root / "pin.json"
    pin = json.loads((probe.parent.parent / "compiler/stage0.json").read_text())
    run(["--reference-pin", root / "absent.json"], INVALID_INPUT, "missing-reference-pin")
    pin_path.write_text("{", encoding="utf-8")
    run(["--reference-pin", pin_path], INVALID_INPUT, "malformed-reference-pin")
    changed = copy.deepcopy(pin)
    changed["schema_version"] = True
    write_json(pin_path, changed)
    run(["--reference-pin", pin_path], INVALID_INPUT, "boolean-reference-schema")
    changed = copy.deepcopy(pin)
    changed["sources"][0]["sha256"] = "0" * 64
    write_json(pin_path, changed)
    run(["--reference-pin", pin_path], INVALID_INPUT, "reference-source-hash-mismatch")
    changed = copy.deepcopy(pin)
    changed["inventory"]["retained_src_rust"]["lines"] -= 1
    write_json(pin_path, changed)
    run(["--reference-pin", pin_path], INVALID_INPUT, "reference-rust-count-mismatch")
    drill_build_inputs(run, pin_path, pin)
    source, source_path, artifacts, artifact_path, stages, module, options = fixture(root)
    pending = run(options, PENDING, "identical-placeholder-artifacts-and-declarations-still-pending")
    assert pending["artifacts"]["execution_verified"] is False
    assert not pending["missing"]
    for label, changed in source_mutations(source):
        write_json(source_path, changed)
        run(options, INVALID_INPUT, label)
    write_json(source_path, source)
    extra = module.parent / "unlisted.hl"
    extra.write_text("unlisted\n", encoding="utf-8")
    run(options, INVALID_INPUT, "unlisted-source-module")
    extra.unlink()
    original = module.read_bytes()
    module.write_bytes(original + b"changed\n")
    run(options, INVALID_INPUT, "source-content-drift")
    module.write_bytes(original)
    for label, changed in artifact_mutations(artifacts):
        write_json(artifact_path, changed)
        run(options, INVALID_INPUT, label)
    write_json(artifact_path, artifacts)
    drill_missing_and_malformed(run, options, source_path, source, artifact_path, artifacts, stages)
    run([*options, "--artifact-bytes-max", "8"], BOUND_EXHAUSTED, "artifact-byte-bound")
    run(["--files-max", "1"], BOUND_EXHAUSTED, "reference-file-bound")
    run(["--tree-entries-max", "1"], BOUND_EXHAUSTED, "source-tree-bound")
    run(["--file-bytes-max", "1"], BOUND_EXHAUSTED, "source-byte-bound")
    run(["--files-max", "0"], INVALID_INPUT, "nonpositive-bound")



def drill_build_inputs(run, pin_path, pin):
    build_inputs = (".cargo/config.toml", "hosts/cloudflare.mjs", "hosts/vercel.mjs",
                    "hosts/vercel-session.mjs")
    paths = {row["path"] for row in pin["sources"]}
    assert set(build_inputs).issubset(paths)
    for path in build_inputs:
        changed = copy.deepcopy(pin)
        for row in changed["sources"]:
            if row["path"] == path:
                row["sha256"] = "0" * 64
        write_json(pin_path, changed)
        run(["--reference-pin", pin_path], INVALID_INPUT, f"build-input-hash-mismatch-{path}")
    changed = copy.deepcopy(pin)
    changed["state"] = "full-bootstrap"
    write_json(pin_path, changed)
    run(["--reference-pin", pin_path], INVALID_INPUT, "unestablished-full-bootstrap-state")


def drill_missing_and_malformed(run, options, source_path, source, artifact_path, artifacts, stages):
    for label, path, restore in (("source-manifest", source_path, source),
                                  ("artifact-manifest", artifact_path, artifacts)):
        path.unlink()
        run(options, INVALID_INPUT, f"missing-{label}")
        path.write_text("{", encoding="utf-8")
        run(options, INVALID_INPUT, f"malformed-{label}")
        path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
        run(options, INVALID_INPUT, f"duplicate-JSON-key-{label}")
        write_json(path, restore)
    original = stages[0].read_bytes()
    for index, path in enumerate(stages):
        path.unlink()
        run(options, INVALID_INPUT, f"missing-stage-{index + 1}")
        path.write_bytes(b"not wasm")
        run(options, INVALID_INPUT, f"malformed-stage-{index + 1}")
        path.write_bytes(b"\x00asm\x01\x00\x00\x00")
        run(options, INVALID_INPUT, f"header-only-stage-{index + 1}")
        path.write_bytes(original)
    stages[1].write_bytes(original + b"\x00\x01\x00")
    changed = copy.deepcopy(artifacts)
    changed["stage2"]["sha256"] = digest(stages[1].read_bytes())
    write_json(artifact_path, changed)
    run(options, INVALID_INPUT, "correct-hashes-but-different-artifact-bytes")
    stages[1].write_bytes(original)
    write_json(artifact_path, artifacts)


def main():
    parser = argparse.ArgumentParser(description="Negative bootstrap prerequisite drills; no compiler builds or execution.")
    parser.add_argument("--probe", type=pathlib.Path, default=pathlib.Path(__file__).with_name("bootstrap-probe.py"))
    parser.add_argument("--case-seconds-max", type=int, default=30, help="caller policy per probe process")
    args = parser.parse_args()
    if args.case_seconds_max <= 0:
        parser.error("--case-seconds-max must be positive")
    output = args.probe.resolve().parent.parent / "output"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bootstrap-probe-drill-", dir=output) as directory:
        drill(pathlib.Path(directory), args.probe.resolve(), args.case_seconds_max)
    print("bootstrap drill: all negative checks passed; no full compiler or bootstrap was executed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
