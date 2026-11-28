import argparse
import json
import pathlib
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
TARGETS = ["native-jsonl", "native-sqlite", "server-postgres", "cloudflare", "vercel"]


def run(command, success=True):
    completed = subprocess.run([str(value) for value in command], cwd=ROOT, capture_output=True)
    if (completed.returncode == 0) != success:
        raise RuntimeError(str(command) + "\n" + completed.stderr.decode(errors="replace"))
    return completed.stdout


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--native", default="output/encoder-native/encoder-native")
    parser.add_argument("--hl", default="target/release/hl")
    parser.add_argument("--fixtures", default="output/encoder-fixtures")
    parser.add_argument("--corpus", action="store_true")
    args = parser.parse_args()
    native, hl, fixtures = [str((ROOT / value).resolve()) for value in [args.native, args.hl, args.fixtures]]
    fixtures = pathlib.Path(fixtures)
    run(["python3", "-B", "scripts/encoder-fixtures.py", fixtures])
    manifest = json.loads((fixtures / "manifest.json").read_text())
    counts = {"exact_fixtures": 0, "trap_fixtures": 0, "rust_corpus": 0, "rejected_mutants": 0,
              "admission_boundaries": 0}
    for fixture in manifest["fixtures"]:
        raw = fixtures / fixture["flat"]
        if fixture["expected"] == "bytes":
            run([native, "--check", raw, fixtures / fixture["wasm"]])
            counts["exact_fixtures"] += 1
        else:
            if run([native, "--trap", raw]).strip() != b"Index":
                raise RuntimeError("selected truncated fixture did not produce Index")
            counts["trap_fixtures"] += 1
    with tempfile.TemporaryDirectory(prefix="encoder-check-", dir=ROOT / "output") as directory:
        scratch = pathlib.Path(directory)
        minimal = fixtures / "minimal.flat"
        expected = fixtures / "minimal.wasm"
        bad = scratch / "mutated.wasm"
        original = expected.read_bytes()
        for index in [0, 4, len(original) - 1]:
            changed = bytearray(original)
            changed[index] ^= 1
            bad.write_bytes(changed)
            run([native, "--check", minimal, bad], success=False)
            counts["rejected_mutants"] += 1
        for length, accepted in [(4194304, True), (4194305, False), (4294967328, False)]:
            raw = scratch / "admission.flat"
            with raw.open("wb") as file:
                file.truncate(length)
            run([native, "--check", raw, expected], success=accepted)
            counts["admission_boundaries"] += 1
        if args.corpus:
            for program in sorted([*ROOT.glob("examples/*.hl"), *ROOT.glob("docs/snippets/*.hl")]):
                for target in TARGETS:
                    command = [hl, "emit", "--target", target]
                    emitted = subprocess.run([*command, "--format", "wasm", str(program)], cwd=ROOT, capture_output=True)
                    if emitted.returncode:
                        if b"has no source form" in emitted.stderr or b"does not support" in emitted.stderr:
                            continue
                        raise RuntimeError(emitted.stderr.decode(errors="replace"))
                    raw = scratch / "corpus.flat"
                    expected = scratch / "corpus.wasm"
                    raw.write_bytes(bytes.fromhex(run([*command, "--format", "flat", program]).decode()))
                    expected.write_bytes(emitted.stdout)
                    run([native, "--check", raw, expected])
                    counts["rust_corpus"] += 1
    print(json.dumps(counts, sort_keys=True))


if __name__ == "__main__":
    main()
