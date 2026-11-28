import argparse
import json
import os
import pathlib
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--generated", default="output/encoder-native/encoder.rs")
    parser.add_argument("--fixtures", default="output/encoder-fixtures")
    args = parser.parse_args()
    original = (ROOT / args.generated).read_text()
    fixtures = (ROOT / args.fixtures).resolve()
    mutations = {
        "narrow-before-admission": (
            "fn admit_input_length(length: u64) -> Result<u32, Trap> {",
            "fn admit_input_length(length: u64) -> Result<u32, Trap> { let length = u64::from(length as u32);"),
        "retain-output-on-reset": ("self.phase = Phase::Ready;", "let _ = &self.phase;"),
        "wrong-byte-index": (".get(at)", ".get(0)"),
    }
    environment = {**os.environ, "RUSTUP_TOOLCHAIN": "1.99.0", "SHIPPY_REMOTE_BUILD": "0"}
    results = []
    with tempfile.TemporaryDirectory(prefix="encoder-mutants-", dir=ROOT / "output") as directory:
        scratch = pathlib.Path(directory)
        for name, (old, new) in mutations.items():
            if original.count(old) != 1:
                raise ValueError("mutation anchor drift: " + name)
            source = scratch / "mutant.rs"
            binary = scratch / "mutant"
            source.write_text(original.replace(old, new))
            subprocess.run(["rustc", "--edition=2024", "-C", "opt-level=3", "-A", "warnings", str(source), "-o", str(binary)],
                           cwd=ROOT, env=environment, check=True)
            tested = subprocess.run([str(binary), "--check", str(fixtures / "all-sections.flat"),
                                     str(fixtures / "all-sections.wasm")], capture_output=True)
            if tested.returncode == 0:
                raise ValueError("native invariant mutation survived: " + name)
            results.append({"name": name, "returncode": tested.returncode,
                            "stderr": tested.stderr.decode(errors="replace")})
    print(json.dumps({"rejected": len(results), "mutants": results}, indent=2))


if __name__ == "__main__":
    main()
