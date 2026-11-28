import argparse
import csv
import datetime
import hashlib
import io
import json
import math
import os
import pathlib
import platform
import statistics
import subprocess
import tempfile
import zoneinfo

ROOT = pathlib.Path(__file__).resolve().parents[1]
T95 = {3: 4.302652729696142, 7: 2.446911848791681, 31: 2.042272456301238}


def now():
    return datetime.datetime.now(zoneinfo.ZoneInfo("Pacific/Honolulu")).isoformat() + " HST"


def digest(path):
    data = pathlib.Path(path).read_bytes()
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def persist(path, value):
    with path.open("x") as file:
        json.dump(value, file, indent=2)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())


def interval(values, repeats):
    mean = statistics.mean(values)
    half = T95[repeats] * statistics.stdev(values) / math.sqrt(repeats)
    return {"mean": mean, "student_t_95": [mean - half, mean + half]}


def sample(text, runs):
    rows = list(csv.DictReader(io.StringIO(text)))
    if len(rows) != 1 or set(rows[0]) != {"runs", "elapsed_ns", "module_bytes"}:
        raise ValueError("batch command must return one CSV measurement with the declared header")
    row = {key: int(value) for key, value in rows[0].items()}
    if row["runs"] != runs or row["elapsed_ns"] <= 0 or row["module_bytes"] < 0:
        raise ValueError("invalid batch count, duration or module length")
    return {**row, "ns_per_encode": row["elapsed_ns"] / runs}


def main():
    os.chdir(ROOT)
    parser = argparse.ArgumentParser()
    parser.add_argument("--program", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--native", required=True)
    parser.add_argument("--baseline-native")
    parser.add_argument("--baseline-manifest")
    parser.add_argument("--rust", default="compiler/bench/target/release/selfhost-bench")
    parser.add_argument("--build-manifest", required=True)
    parser.add_argument("--repeats", type=int, choices=tuple(T95), default=31)
    parser.add_argument("--runs", type=int, required=True)
    parser.add_argument("--first", choices=["native", "rust"], required=True)
    parser.add_argument("--role", choices=["exploratory", "confirmation"], required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    if not 0 < args.runs <= 4294967295:
        parser.error("runs must be a positive u32")
    for name in ["program", "prefix", "native", "rust", "out", "build_manifest"]:
        setattr(args, name, str(pathlib.Path(getattr(args, name)).resolve()))
    if bool(args.baseline_native) != bool(args.baseline_manifest):
        parser.error("baseline-native and baseline-manifest must be supplied together")
    if args.baseline_native:
        args.baseline_native = str(pathlib.Path(args.baseline_native).resolve())
        args.baseline_manifest = str(pathlib.Path(args.baseline_manifest).resolve())
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    log = out / "events.jsonl"

    def record(value):
        with log.open("a") as file:
            file.write(json.dumps({"at": now(), **value}) + "\n")
            file.flush()
            os.fsync(file.fileno())

    def run(command):
        completed = subprocess.run(command, cwd=ROOT, text=True, capture_output=True)
        record({"command": command, "returncode": completed.returncode,
                "stdout": completed.stdout, "stderr": completed.stderr})
        completed.check_returncode()
        return completed.stdout

    paths = [path for directory in [ROOT / "src", ROOT / "compiler", ROOT / "scripts"]
             for path in directory.rglob("*")
             if path.is_file() and "target" not in path.parts and "__pycache__" not in path.parts
             and path.suffix in {".rs", ".wat", ".c", ".py", ".hl", ".toml", ".lock"}]
    paths += [ROOT / "Cargo.toml", ROOT / "Cargo.lock", pathlib.Path(args.build_manifest),
              pathlib.Path(args.program), pathlib.Path(args.prefix + ".flat"),
              pathlib.Path(args.prefix + ".wasm"), pathlib.Path(args.rust), pathlib.Path(args.native)]
    build = json.loads(pathlib.Path(args.build_manifest).read_text())
    paths += [pathlib.Path(path) for path in build["artifacts"]]
    if args.baseline_native:
        build["baseline"] = json.loads(pathlib.Path(args.baseline_manifest).read_text())
        paths += [pathlib.Path(args.baseline_native), pathlib.Path(args.baseline_manifest)]
        paths += [pathlib.Path(path) for path in build["baseline"]["artifacts"]]
    paths = sorted(set(path.resolve() for path in paths))

    def snapshot():
        return {str(path): digest(path) for path in paths}

    pins = snapshot()
    persist(out / "preflight.json", {"at": now(), "arguments": vars(args), "pins": pins,
            "source_sha": run(["git", "rev-parse", "HEAD"]).strip(),
            "host": platform.node(), "kernel": platform.release(),
            "affinity": sorted(os.sched_getaffinity(0)), "build": build,
            "rustc": run(["rustc", "+1.99.0", "--version"]),
            "cpu": pathlib.Path("/proc/cpuinfo").read_text(),
            "estimand": "mean paired native/rust ratio; Student t 95% interval",
            "acceptance": "no production-default adoption; report all planned pairs including failure"})
    try:
        with tempfile.TemporaryDirectory(prefix="encoder-oracle-", dir=ROOT / "output") as directory:
            reference = str(pathlib.Path(directory) / "reference")
            run([args.rust, "--fixture", args.program, reference])
            for suffix in [".flat", ".wasm"]:
                if pathlib.Path(reference + suffix).read_bytes() != pathlib.Path(args.prefix + suffix).read_bytes():
                    raise ValueError("fixture differs from current Rust reference: " + suffix)
        commands = {
            "rust": [args.rust, "--rust-batch", args.program, str(args.runs)],
            "native": [args.native, args.prefix + ".flat", args.prefix + ".wasm", str(args.runs)],
        }
        if args.baseline_native:
            commands["baseline"] = [args.baseline_native, args.prefix + ".flat", args.prefix + ".wasm", str(args.runs)]
        expected_bytes = pathlib.Path(args.prefix + ".wasm").stat().st_size

        def measured(name):
            row = sample(run(commands[name]), args.runs)
            if row["module_bytes"] != expected_bytes:
                raise ValueError("batch returned a different module length")
            if snapshot() != pins:
                raise ValueError("pinned source, input or executable changed during measurement")
            return row

        warmup = {name: measured(name) for name in commands}
        rows = []
        for pair in range(args.repeats):
            initial = [args.first, "native" if args.first == "rust" else "rust"]
            if args.baseline_native:
                initial.append("baseline")
                offset = pair % 3
                order = initial[offset:] + initial[:offset]
            else:
                order = initial if pair % 2 == 0 else list(reversed(initial))
            row = {"pair": pair, "order": order}
            record({"phase": "pair_start", **row})
            for name in order:
                row[name] = measured(name)
            record({"phase": "pair_complete", **row})
            rows.append(row)
        result = {"complete": True, "at": now(), "repeats": args.repeats, "runs": args.runs,
                  "warmup_excluded": warmup, "samples": rows,
                  "native_over_rust": interval([r["native"]["ns_per_encode"] / r["rust"]["ns_per_encode"] for r in rows], args.repeats),
                  "native_minus_rust_ns": interval([r["native"]["ns_per_encode"] - r["rust"]["ns_per_encode"] for r in rows], args.repeats)}
        if args.baseline_native:
            result["native_over_baseline"] = interval([r["native"]["ns_per_encode"] / r["baseline"]["ns_per_encode"] for r in rows], args.repeats)
        for name in commands:
            result[name + "_ns"] = interval([row[name]["ns_per_encode"] for row in rows], args.repeats)
        persist(out / "summary.json", result)
        print(json.dumps({key: value for key, value in result.items() if key not in {"samples", "warmup_excluded"}}, indent=2))
    except BaseException as error:
        record({"phase": "failed", "error": str(error)})
        persist(out / "failure.json", {"complete": False, "at": now(), "error": str(error)})
        raise


if __name__ == "__main__":
    main()
