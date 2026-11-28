#!/usr/bin/env python3
import argparse
import hashlib
import json
import math
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
RUNNER_SOURCE = (ROOT / "scripts/encoder-measure.py").read_bytes()
FLAT = b"deterministic-flat"
WASM = b"deterministic-wasm"
RUNS = 10
REPEATS = 3
T95_THREE = 4.302652729696142

FAKE = r'''
import json
import pathlib
import sys

path = pathlib.Path(__file__).resolve()
root = path.parent.parent
kind = path.name
if kind == "git":
    print("fake-source-sha")
    raise SystemExit(0)
if kind == "rustc":
    print("rustc fake-drill-only")
    raise SystemExit(0)
control = json.loads((root / "control.json").read_text())
if kind == "rust" and sys.argv[1] == "--fixture":
    prefix = pathlib.Path(sys.argv[3])
    prefix.with_suffix(".flat").write_bytes(bytes.fromhex(control["flat"]))
    prefix.with_suffix(".wasm").write_bytes(bytes.fromhex(control["wasm"]))
    print("fake fixture generated")
    raise SystemExit(0)
state = root / ("calls-" + kind + ".json")
count = json.loads(state.read_text()) + 1 if state.exists() else 1
state.write_text(json.dumps(count))
runs = int(sys.argv[-1])
elapsed = (100 if kind == "rust" else 200 * max(1, count - 1)) * (1 << max(0, count - 2))
mode = control["mode"] if kind == "native" and count == 3 else "success"
if mode == "failure":
    print("fake retained stdout")
    print("fake retained stderr", file=sys.stderr)
    raise SystemExit(9)
if mode == "source-mutation":
    (root / "src/sentinel.rs").write_text("changed during fake sample\n")
if mode == "wrong-runs":
    runs += 1
if mode == "zero-elapsed":
    elapsed = 0
if mode == "negative-elapsed":
    elapsed = -1
print("runs,elapsed_ns,module_bytes")
print(str(runs) + "," + str(elapsed) + "," + str(len(bytes.fromhex(control["wasm"]))))
if mode == "extra-csv":
    print(str(runs) + ",100,18")
'''


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def identity(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(directory, mode):
    for name in ["scripts", "src", "compiler", "bin", "output", "elsewhere"]:
        (directory / name).mkdir(parents=True)
    (directory / "scripts/encoder-measure.py").write_bytes(RUNNER_SOURCE)
    (directory / "Cargo.toml").write_text("[workspace]\n")
    (directory / "Cargo.lock").write_text("version = 4\n")
    (directory / "src/sentinel.rs").write_text("original fake source\n")
    (directory / "program.hl").write_text("fake source, never compiled\n")
    (directory / "input.flat").write_bytes(FLAT)
    (directory / "input.wasm").write_bytes(WASM)
    (directory / "control.json").write_text(json.dumps({"mode": mode, "flat": FLAT.hex(), "wasm": WASM.hex()}))
    executable = "#!" + sys.executable + "\n" + FAKE
    for name in ["git", "rustc", "rust", "native"]:
        path = directory / "bin" / name
        path.write_text(executable)
        path.chmod(0o700)
    (directory / "generated.rs").write_text("fake generated artifact\n")
    manifest = {"artifacts": {str(directory / "generated.rs"): identity(directory / "generated.rs")},
                "backend": "deterministic-fake-drill-only"}
    (directory / "manifest.json").write_text(json.dumps(manifest))
    return [sys.executable, str(directory / "scripts/encoder-measure.py"),
            "--program", "program.hl", "--prefix", "input", "--native", "bin/native",
            "--rust", "bin/rust", "--build-manifest", "manifest.json", "--repeats", str(REPEATS),
            "--runs", str(RUNS), "--first", "native", "--role", "exploratory", "--out", "results"]


def invoke(directory, command):
    environment = {**os.environ, "PATH": str(directory / "bin") + os.pathsep + os.environ.get("PATH", ""),
                   "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run(command, cwd=directory / "elsewhere", env=environment,
                            text=True, capture_output=True, check=False)
    (directory / "runner.stdout").write_text(result.stdout)
    (directory / "runner.stderr").write_text(result.stderr)
    return result


def events(directory):
    return [json.loads(line) for line in (directory / "results/events.jsonl").read_text().splitlines()]


def failed(directory, completed, expected):
    require(completed.returncode != 0, "invalid measurement unexpectedly succeeded")
    require(not (directory / "results/summary.json").exists(), "failed measurement published a summary")
    failure = json.loads((directory / "results/failure.json").read_text())
    require(failure["complete"] is False and expected in failure["error"], "failure reason not retained")
    require((directory / "results/preflight.json").is_file(), "failed measurement lost preflight")
    records = events(directory)
    require(records[-1].get("phase") == "failed", "failure event not retained")
    return records


def oracle_case(directory, suffix):
    command = prepare(directory, "success")
    path = directory / ("input" + suffix)
    original = path.read_bytes()
    path.write_bytes(b"X" + original[1:])
    require(len(path.read_bytes()) == len(original), "oracle drill changed fixture length")
    records = failed(directory, invoke(directory, command), "fixture differs from current Rust reference")
    require(not (directory / "calls-native.json").exists(), "wrong oracle reached native timing")
    require(not (directory / "calls-rust.json").exists(), "wrong oracle reached Rust timing")
    require(any("--fixture" in record.get("command", []) for record in records), "fresh oracle was not invoked")


def rejected_case(directory, mode, expected):
    command = prepare(directory, mode)
    sentinel = directory / "src/sentinel.rs"
    original = sentinel.read_bytes()
    try:
        records = failed(directory, invoke(directory, command), expected)
        if mode == "source-mutation":
            require(sentinel.read_bytes() != original, "source mutation never happened")
        calls = [record for record in records if record.get("command", [None])[0] == str(directory / "bin/native")]
        require(len(calls) == 3, "drill must retain warmup, successful and failing native samples")
        require(any(record.get("phase") == "pair_start" for record in records), "failed pair provenance lost")
        require(sum(record.get("phase") == "pair_complete" for record in records) == 1, "completed pair evidence lost")
        if mode == "failure":
            require(calls[-1]["returncode"] == 9, "child exit code lost")
            require("fake retained stdout" in calls[-1]["stdout"], "failed child stdout lost")
            require("fake retained stderr" in calls[-1]["stderr"], "failed child stderr lost")
    finally:
        sentinel.write_bytes(original)
    require(sentinel.read_bytes() == original, "owned fake source was not restored")


def success_case(directory):
    command = prepare(directory, "success")
    completed = invoke(directory, command)
    require(completed.returncode == 0, "positive fake measurement failed: " + completed.stderr)
    summary = json.loads((directory / "results/summary.json").read_text())
    preflight = json.loads((directory / "results/preflight.json").read_text())
    require(preflight["rustc"] == "rustc fake-drill-only\n", "drill invoked the real toolchain")
    require(summary["complete"] is True and len(summary["samples"]) == REPEATS, "planned samples missing")
    ratios = [row["native"]["ns_per_encode"] / row["rust"]["ns_per_encode"] for row in summary["samples"]]
    require(ratios == [2.0, 4.0, 6.0], "warmup leaked into known-ratio samples")
    interval = summary["native_over_rust"]
    half = T95_THREE * 2 / math.sqrt(REPEATS)
    require(interval["mean"] == 4.0, "incorrect mean paired ratio")
    require(all(math.isclose(actual, expected, rel_tol=0, abs_tol=0.000000000001)
                for actual, expected in zip(interval["student_t_95"], [4 - half, 4 + half])), "incorrect Student t95 interval")
    require([row["order"] for row in summary["samples"]] == [["native", "rust"], ["rust", "native"], ["native", "rust"]], "pair order not alternated")
    require(summary["warmup_excluded"]["native"]["elapsed_ns"] == 200, "warmup evidence lost")
    files = {str(path.relative_to(directory / "results")): identity(path)
             for path in (directory / "results").rglob("*") if path.is_file()}
    repeated = invoke(directory, command)
    require(repeated.returncode != 0, "existing output directory accepted")
    require(files == {str(path.relative_to(directory / "results")): identity(path)
                      for path in (directory / "results").rglob("*") if path.is_file()}, "existing evidence overwritten")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=pathlib.Path)
    args = parser.parse_args()
    (ROOT / "output").mkdir(exist_ok=True)
    if args.out is None:
        directory = pathlib.Path(tempfile.mkdtemp(prefix="encoder-measure-drill.", dir=ROOT / "output"))
    else:
        directory = args.out.resolve()
        directory.mkdir(parents=True, exist_ok=False)
    cases = [("success-ratio-existing-output", success_case),
             ("wrong-flat-same-length", lambda path: oracle_case(path, ".flat")),
             ("wrong-wasm-same-length", lambda path: oracle_case(path, ".wasm"))]
    for mode, reason in [("failure", "returned non-zero exit status 9"),
                         ("extra-csv", "one CSV measurement"),
                         ("wrong-runs", "invalid batch count"),
                         ("zero-elapsed", "invalid batch count"),
                         ("negative-elapsed", "invalid batch count"),
                         ("source-mutation", "changed during measurement")]:
        cases.append((mode, lambda path, mode=mode, reason=reason: rejected_case(path, mode, reason)))
    results = []
    for name, run in cases:
        run(directory / name)
        results.append({"case": name, "passed": True})
    (directory / "summary.json").write_text(json.dumps({"cases": results, "passed": True,
        "runner_sha256": hashlib.sha256(RUNNER_SOURCE).hexdigest()}, indent=2) + "\n")
    print("encoder-measure-drill: " + str(len(results)) + " deterministic cases passed; retained " + str(directory))


if __name__ == "__main__":
    main()
