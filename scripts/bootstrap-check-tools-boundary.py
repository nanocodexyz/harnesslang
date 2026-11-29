import argparse
import importlib.util
import json
import pathlib
import struct
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
RUNNER = ROOT / "scripts/bootstrap-check-tools.py"
RUNNER_RAW = RUNNER.read_bytes()
spec = importlib.util.spec_from_file_location("tools_boundary_runner", RUNNER)
runner = importlib.util.module_from_spec(spec)
exec(compile(RUNNER_RAW, str(RUNNER), "exec"), runner.__dict__)
pin, verify = runner.ORACLE.pin, runner.ORACLE.verify
WITNESS_TOOLS = 2400
WITNESS_SOURCE_BYTES = 78100
WITNESS_SECTION_BYTES = 4 + WITNESS_TOOLS * 56
CORRECT = "tk_output_bytes(tools.len())"
RESTORED = "count(tools.len())"


def arguments():
    parser = argparse.ArgumentParser(description="Real Rust oracle-only tool-section byte-bound regression; no HL candidate executes.")
    for name in ("oracle", "oracle-manifest", "program", "composition", "out"):
        parser.add_argument("--" + name, required=True, type=pathlib.Path)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve())
    return args


def command(out, name, values):
    result = subprocess.run(values, capture_output=True, timeout=runner.FRONT.PROCESS_SECONDS_MAX)
    stdout, stderr = out / (name + ".stdout"), out / (name + ".stderr")
    with stdout.open("xb") as stream:
        stream.write(result.stdout)
    with stderr.open("xb") as stream:
        stream.write(result.stderr)
    row = dict(arguments=[str(value) for value in values], returncode=result.returncode,
               stdout=pin(stdout), stderr=pin(stderr))
    with (out / (name + ".command.json")).open("x") as stream:
        json.dump(row, stream, indent=2)
    return result, row


def witness(out):
    raw = b"harness h\n" + b"".join(("tool t" + str(i) + "() -> text effect none\n").encode() for i in range(WITNESS_TOOLS))
    if len(raw) != WITNESS_SOURCE_BYTES or len(raw) > runner.SOURCE_BYTES_MAX:
        raise ValueError("boundary witness source admission differs")
    path = out / "witness.hl"
    with path.open("xb") as stream:
        stream.write(raw)
    return path


def accepted(args, source):
    result, row = command(args.out, "corrected", [args.oracle, source])
    if result.returncode:
        raise ValueError("corrected real oracle rejected boundary witness")
    value = runner.protocol(result.stdout.strip())
    raw = value.get("raw", b"")
    section_bytes = struct.unpack_from("<11I", raw, 4)[9] if len(raw) >= runner.HEADER_BYTES else 0
    projection = value.get("projection", {})
    expected = [(13, i) for i in range(WITNESS_TOOLS)]
    if value["status"] != "prefix" or projection.get("unchecked_frontier") != expected:
        raise ValueError("boundary witness must retain all2400 explicit unchecked tool items")
    if len(projection.get("tools", [])) != WITNESS_TOOLS or section_bytes != WITNESS_SECTION_BYTES:
        raise ValueError("boundary witness must serialize exactly134404 tools-section bytes")
    return dict(command=row, frontier_count=len(expected), tools_count=WITNESS_TOOLS,
                tools_section_bytes=section_bytes, kind="oracle-only regression, not HL semantic parity")


def restoration(args, manifest, source):
    generated = pathlib.Path(manifest["generated"]["path"])
    raw = generated.read_text()
    if raw.count(CORRECT) != 1:
        raise ValueError("oracle byte-bound restoration anchor absent or ambiguous")
    mutant = args.out / "restored-node-bound.rs"
    with mutant.open("x") as stream:
        stream.write(raw.replace(CORRECT, RESTORED))
    executable = args.out / "restored-node-bound"
    values = list(manifest["oracle_build"]["command"])
    if len(values) != 10 or values[7] != str(generated) or values[9] != str(args.oracle):
        raise ValueError("oracle build provenance command differs")
    values[7], values[9] = str(mutant), str(executable)
    built, build = command(args.out, "restoration-build", values)
    if built.returncode:
        raise ValueError("restoration mutant did not compile; not a boundary detection")
    result, row = command(args.out, "restoration", [executable, source])
    if result.returncode != 101 or b"assertion failed: value <= NODES_MAX" not in result.stderr:
        raise ValueError("restored node-bound header must fail its exact assertion")
    return dict(source=pin(mutant), executable=pin(executable), build=build, command=row,
                kind="oracle-only node-limit restoration detected; NOT HL semantic-mutant kill")


def main():
    args = arguments()
    manifest = json.loads(args.oracle_manifest.read_bytes())
    build = manifest.get("oracle_build")
    if not build or build["returncode"] or pathlib.Path(build["executable"]["path"]) != args.oracle:
        raise ValueError("compiled actual oracle required")
    pins = [dict(value, bytes=pathlib.Path(value["path"]).stat().st_size) for value in runner.provenance(args)]
    pins += [pin(pathlib.Path(__file__).resolve()), pin(RUNNER)]
    pins += [pin(pathlib.Path(value.__file__)) for value in (runner.PROGRAM, runner.FRONT)]
    verify(pins)
    if RUNNER.read_bytes() != RUNNER_RAW:
        raise ValueError("consumed boundary runner changed")
    args.out.mkdir(parents=True, exist_ok=False)
    source = witness(args.out)
    pins.append(pin(source))
    good = accepted(args, source)
    wrong = restoration(args, manifest, source)
    verify(pins)
    result = dict(passed=True, kind="actual Rust oracle-only boundary regression", source=pin(source),
                  corrected=good, restored_node_limit=wrong, pins=pins, candidate_executed=False)
    with (args.out / "summary.json").open("x") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
    print("bootstrap tools oracle boundary: 2400frontier/134404section bytes; restoration assertion detected; oracle ONLY")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print("bootstrap tools oracle boundary: " + str(error), file=sys.stderr)
        sys.exit(1)
