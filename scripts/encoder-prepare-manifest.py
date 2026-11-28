import hashlib
import json
import os
import pathlib
import subprocess
import sys


def artifact(path):
    path = pathlib.Path(path).resolve()
    data = path.read_bytes()
    return {"path": str(path), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def main():
    if len(sys.argv) not in [4, 5] or len(sys.argv) == 5 and sys.argv[4] != "--borrow-reads":
        raise ValueError("usage: encoder-prepare-manifest.py <out> <source.hl> <cargo-target> [--borrow-reads]")
    out, source, target = map(pathlib.Path, sys.argv[1:4])
    metadata = {
        "version": 1,
        "backend": "restricted-checked-ir-to-rust",
        "borrow_reads": len(sys.argv) == 5,
        "source": artifact(source),
        "generator": artifact(target / "release/encoder-aot"),
        "generated": artifact(out / "encoder.rs"),
        "executable": artifact(out / "encoder-native"),
        "adapter_sources": [artifact(path) for path in [
            "compiler/pure-bench/src/main.rs", "compiler/pure-bench/runtime.rs",
            "compiler/pure-bench/driver.rs", "compiler/pure-bench/Cargo.lock",
            "compiler/pure-bench/Cargo.toml", "scripts/prepare-encoder-native.sh",
            "scripts/encoder-prepare-manifest.py"]],
        "environment": {name: os.environ.get(name) for name in [
            "RUSTUP_TOOLCHAIN", "CARGO_TARGET_DIR", "CARGO_BUILD_JOBS", "SHIPPY_REMOTE_BUILD"]},
        "rustc": subprocess.check_output(["rustc", "--version", "--verbose"], text=True),
        "cargo": subprocess.check_output(["cargo", "--version"], text=True).strip(),
        "commands": [
            ["cargo", "build", "--release", "--locked", "--offline", "--manifest-path", "compiler/pure-bench/Cargo.toml"],
            [str(target / "release/encoder-aot"), str(source), str(out / "encoder.rs")] + sys.argv[4:],
            ["rustc", "--edition=2024", "-C", "opt-level=3", "-C", "debuginfo=1", "-A", "warnings", str(out / "encoder.rs"), "-o", str(out / "encoder-native")]],
        "batch_scope": "native encode call, output borrow/black_box, output drop/reset; input prepared and oracle/recovery checks outside timer",
    }
    metadata["artifacts"] = [metadata[key]["path"] for key in ["source", "generator", "generated", "executable"]]
    metadata["artifacts"] += [entry["path"] for entry in metadata["adapter_sources"]]
    rustc_path = subprocess.check_output(["rustup", "which", "rustc"], text=True).strip()
    metadata["rustc_artifact"] = artifact(rustc_path)
    metadata["artifacts"].append(metadata["rustc_artifact"]["path"])
    (out / "manifest.json").write_text(json.dumps(metadata, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
