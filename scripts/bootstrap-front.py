import argparse
import concurrent.futures
import hashlib
import json
import pathlib
import re
import struct
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROGRAM = ROOT / "compiler/front/lex.hl"
SOURCE_BYTES_MAX = 131072
HEADER_BYTES = 13
NUMBER_BYTES = 8
TOKEN_BYTES_PER_SOURCE_BYTE = HEADER_BYTES + NUMBER_BYTES
GENERATION_SEEDS_MAX = 64
GENERATION_FRAGMENTS_MAX = 32
GENERATOR_MULTIPLIER = 1664525
GENERATOR_INCREMENT = 1013904223
GENERATOR_MODULUS = 4294967296
PROCESS_SECONDS_MAX = 120
TOKEN_NAME = 1
TOKEN_NUMBER = 2
TOKEN_TEXT = 3
TOKEN_SYMBOL = 4
TOKEN_END = 5
ERROR_CATEGORIES = range(1, 11)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")


def pin(path):
    return {"path": str(path), "sha256": digest(path.read_bytes())}


def command(arguments, directory, name, seconds_max, accepted=(0,)):
    arguments = [str(value) for value in arguments]
    try:
        result = subprocess.run(arguments, cwd=ROOT, capture_output=True, timeout=seconds_max)
    except subprocess.TimeoutExpired as error:
        (directory / (name + ".stdout")).write_bytes(error.stdout or b"")
        (directory / (name + ".stderr")).write_bytes(error.stderr or b"")
        write_json(directory / (name + ".command.json"), {
            "arguments": arguments, "bound": "process_seconds_max", "seconds_max": seconds_max,
        })
        raise RuntimeError(f"bound process_seconds_max: {name}") from error
    stdout = directory / (name + ".stdout")
    stderr = directory / (name + ".stderr")
    stdout.write_bytes(result.stdout)
    stderr.write_bytes(result.stderr)
    write_json(directory / (name + ".command.json"), {
        "arguments": arguments, "returncode": result.returncode,
        "stdout": pin(stdout), "stderr": pin(stderr),
    })
    if result.returncode not in accepted:
        raise RuntimeError(f"command failed ({result.returncode}): {name}; see {stderr}")
    return result.stdout


def permanent_seeds():
    cases = {
        "empty": "", "whitespace": " \t\r\n\r\n", "names": "_ a Z a0 _0 a_b9",
        "decimal": "0 1 9 10 1_000 0__ 18446744073709551615",
        "hexadecimal": "0x0 0xff 0xAB_CD 0x__f__ 0xffffffffffffffff",
        "symbols": "{ } ( ) < <= > >= , : = == != -> => + ++ - * / % [ ] . |",
        "symbol-adjacency": "<==>===!=->=>+++---||//**..[[{{}}]]",
        "text-empty": '""', "text-escapes": r'"a\n\"\\z"',
        "text-unicode": '"αé🙂漢字\r\t\x00" _\n"🙂"',
        "text-columns": '"🙂é"\tname\r\n"漢字" .',
        "byte-ascii": "'a' ' ' '\t' '\r' '\x00' '\x7f'",
        "byte-escapes": r"'\n' '\\' '\''",
        "decimal-overflow": "18446744073709551616",
        "hex-overflow": "0x10000000000000000",
        "decimal-long-overflow": "9" * 128,
        "hex-empty": "0x", "hex-underscores-empty": "0x____",
        "hex-nondigit": "0xg", "hex-uppercase-prefix": "0X1",
        "decimal-letter": "123abc", "decimal-underscore-letter": "12__a",
        "hex-letter": "0xfz", "hex-underscore-letter": "0xf__z",
        "byte-unknown-escape": r"'\t'", "byte-backslash-eof": "'\\",
        "byte-empty": "''", "byte-eof": "'", "byte-newline": "'\n'",
        "byte-unicode": "'é'", "byte-unicode-wide": "'🙂'",
        "byte-unclosed": "'a", "byte-too-long": "'ab'",
        "text-eof": '"abc', "text-newline": '"abc\ndef"',
        "text-unknown-escape": r'"a\t"', "text-backslash-eof": '"a\\',
        "text-unicode-bad-escape": '"🙂é\\t"',
        "unexpected-unicode": "é", "unexpected-wide": "🙂",
        "unexpected-nonascii-space": "\u00a0", "unexpected-bom": "\ufeff",
        "unexpected-exclamation": "!", "unexpected-semicolon": ";",
        "unexpected-control": "\x00", "unexpected-comment": "// comment\n#",
        "error-line": '\n\r\t"🙂"\n  23z',
        "line-cr": "a\rb\r\nc", "line-tabs": "\t_\t\r name\nlast",
        "source-max-space": " " * SOURCE_BYTES_MAX,
        "source-max-lines": "\n" * SOURCE_BYTES_MAX,
        "source-max-name": "a" * SOURCE_BYTES_MAX,
        "source-max-symbols": "+" * SOURCE_BYTES_MAX,
        "source-max-zero": "0" * SOURCE_BYTES_MAX,
        "source-max-text": '"' + "a" * (SOURCE_BYTES_MAX - 2) + '"',
        "source-max-unicode-text": '"' + "é" * ((SOURCE_BYTES_MAX - 2) // 2) + '"',
        "source-over-bound": " " * (SOURCE_BYTES_MAX + 1),
        "source-over-bound-unicode": "é" * (SOURCE_BYTES_MAX // 2 + 1),
        "source-over-bound-wide": "🙂" * (SOURCE_BYTES_MAX // 4 + 1),
        "source-conversion-bound": "漢" * SOURCE_BYTES_MAX,
    }
    return [("seed/" + name, text.encode()) for name, text in sorted(cases.items())]


def generated_seeds():
    fragments = ("a", "_", "0", "9", "0x", "_f", "18446744073709551615",
                 " ", "\t", "\r", "\n", "'", '"', "\\", "n", "é", "🙂",
                 "<=", ">=", "!", "!=", "=>", "-", "->", "+", "++", "|", "\x00")
    cases = []
    for seed in range(GENERATION_SEEDS_MAX):
        state = seed + 1
        parts = []
        for _ in range(GENERATION_FRAGMENTS_MAX):
            state = (state * GENERATOR_MULTIPLIER + GENERATOR_INCREMENT) % GENERATOR_MODULUS
            parts.append(fragments[state % len(fragments)])
        cases.append((f"generated/fragments-{seed:03}", "".join(parts).encode()))
    bases = ('0xffffffffffffffff', '18446744073709551615', "'\\n'", '"🙂\\n"', "a\n<=>=++")
    replacements = ("", "_", "é", "\\", "\n", "0", "z", "'")
    for index, base in enumerate(bases):
        for offset in range(len(base) + 1):
            replacement = replacements[(index + offset) % len(replacements)]
            value = base[:offset] + replacement + base[offset + 1:]
            cases.append((f"generated/edit-{index}-{offset:02}", value.encode()))
    return cases


def tracked_sources():
    result = subprocess.run(["git", "ls-files", "-z", "--", "*.hl"], cwd=ROOT,
                            capture_output=True, check=True, timeout=PROCESS_SECONDS_MAX)
    cases = []
    excluded = []
    for encoded in sorted(result.stdout.split(b"\x00")):
        if not encoded:
            continue
        relative = encoded.decode()
        source = (ROOT / relative).read_bytes()
        entry = {"path": relative, "source_bytes": len(source), "sha256": digest(source)}
        if len(source) > SOURCE_BYTES_MAX:
            excluded.append(dict(entry, reason="source_bytes_max"))
        else:
            source.decode("utf8")
            cases.append(("tracked/" + relative, source))
    return cases, excluded


def protocol(data, source_bytes):
    if data == b"bound source_bytes_max":
        if source_bytes <= SOURCE_BYTES_MAX:
            raise ValueError("source bound returned within policy")
        return {"status": "bound", "bound": "source_bytes_max"}
    if source_bytes > SOURCE_BYTES_MAX:
        raise ValueError("missing source bound result")
    if data.startswith(b"error "):
        parts = data.decode("ascii").split(" ")
        if len(parts) != 4 or any(not part.isdecimal() for part in parts[1:]):
            raise ValueError("malformed error protocol")
        line, column, category = map(int, parts[1:])
        if line < 1 or column < 1 or category not in ERROR_CATEGORIES:
            raise ValueError("invalid error category or position")
        return {"status": "error", "line": line, "column": column, "category": category}
    if not data.startswith(b"ok "):
        raise ValueError("missing canonical protocol prefix")
    encoded = data[len(b"ok "):]
    token_bytes_max = source_bytes * TOKEN_BYTES_PER_SOURCE_BYTE + HEADER_BYTES
    if len(encoded) > token_bytes_max * 2:
        raise ValueError("canonical token byte bound exceeded")
    raw = bytes.fromhex(encoded.decode("ascii"))
    if raw.hex().encode() != encoded:
        raise ValueError("noncanonical token hex")
    offset = 0
    tokens = 0
    ended = False
    for _ in range(source_bytes + 1):
        if offset == len(raw):
            break
        if ended or len(raw) - offset < HEADER_BYTES:
            raise ValueError("trailing or truncated record")
        kind, line, column, length = struct.unpack_from("<BIII", raw, offset)
        offset += HEADER_BYTES
        if line < 1 or column < 1 or length > len(raw) - offset:
            raise ValueError("invalid token position or payload length")
        payload = raw[offset:offset + length]
        offset += length
        if kind == TOKEN_NUMBER:
            if length != NUMBER_BYTES:
                raise ValueError("invalid number payload")
        elif kind in (TOKEN_NAME, TOKEN_TEXT, TOKEN_SYMBOL):
            payload.decode("utf8")
        elif kind == TOKEN_END:
            if length != 0:
                raise ValueError("nonempty end payload")
            ended = True
        else:
            raise ValueError("unknown token kind")
        tokens += 1
    if not ended or offset != len(raw):
        raise ValueError("missing end record or token count bound exceeded")
    return {"status": "ok", "tokens": tokens, "token_bytes": len(raw)}


def finished(path):
    values = []
    for line in path.read_text().splitlines():
        status = json.loads(line).get("record", {}).get("status", {}).get("status", {})
        if "finished" in status:
            values.append(status["finished"])
    if len(values) != 1:
        raise ValueError(f"expected exactly one finished record: {path}")
    finish = values[0]
    if finish.get("outcome") != "completed" or not isinstance(finish.get("result"), str):
        raise ValueError(f"expected completed text result: {path}: {finish}")
    return finish["result"].encode()


def parse_compare(args, directory, source, token_paths):
    expected = command([args.parse_oracle, "source", source], directory,
                       "parse-source", args.seconds_max)
    for name, path in token_paths:
        actual = command([args.parse_oracle, "tokens", path], directory,
                         "parse-" + name, args.seconds_max)
        if actual != expected:
            raise ValueError(f"Rust parser source/token interchange differs: {name}")
    return {"matched": True, "status": "ok" if expected.startswith(b"ok ") else "error",
            "streams": [name for name, _ in token_paths]}


def compare(index, case, args, module):
    name, source_bytes = case
    directory = args.out / "cases" / f"{index:04}"
    directory.mkdir(parents=True)
    source = directory / "source.hl"
    source.write_bytes(source_bytes)
    result = {"name": name, "source": pin(source), "source_bytes": len(source_bytes)}
    write_json(directory / "input.json", result)
    try:
        expected = command([args.oracle, source], directory, "oracle", args.seconds_max)
        result["oracle"] = protocol(expected, len(source_bytes))
        command([args.hl, "run", args.program, "--handler", "tokenize", "--arg-file", source],
                directory, "interpreter", args.seconds_max)
        interpreted = finished(directory / "interpreter.stdout")
        (directory / "interpreter.result").write_bytes(interpreted)
        result["interpreter_match"] = interpreted == expected
        token_paths = [("interpreter", directory / "interpreter.result")]
        if args.host is not None:
            command([args.host, "run", "--module", module, "--journal", directory / "journal",
                     "--cwd", directory, "--handler", "compile", "--args",
                     '{"input_path":"source.hl","output_path":"compiled.out"}'],
                    directory, "native", args.seconds_max)
            compiled = (directory / "compiled.out").read_bytes()
            result["native_match"] = compiled == expected
            token_paths.append(("native", directory / "compiled.out"))
        if not result["interpreter_match"] or result.get("native_match") is False:
            raise ValueError("canonical token bytes, error category/location, or source bound differ")
        if args.parse_oracle is not None and result["oracle"]["status"] == "ok":
            result["parser"] = parse_compare(args, directory, source, token_paths)
        result["passed"] = True
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        result["passed"] = False
        result["failure"] = str(error)
    write_json(directory / "result.json", result)
    return result


def prepare(args):
    if args.out.exists() and any(args.out.iterdir()):
        raise ValueError("output directory must be empty; preserve prior evidence")
    args.out.mkdir(parents=True, exist_ok=True)
    required = [args.hl, args.oracle, args.program]
    if args.parse_oracle is not None:
        required.append(args.parse_oracle)
    for path in required:
        if not path.is_file():
            raise ValueError(f"required file absent: {path}")
    if args.host is not None and not args.host.is_file():
        raise ValueError("native host path absent; omit --host for interpreter-only coverage")
    bounds = dict(re.findall(r"const (\w+): u64 = (\d+)", args.program.read_text()))
    token_bytes_max = SOURCE_BYTES_MAX * TOKEN_BYTES_PER_SOURCE_BYTE + HEADER_BYTES
    expected_bounds = {"source_bytes_max": SOURCE_BYTES_MAX,
                       "source_conversion_bytes_max": SOURCE_BYTES_MAX * 3,
                       "tokens_bytes_max": token_bytes_max,
                       "result_bytes_max": 3 + token_bytes_max * 2}
    for name, value in expected_bounds.items():
        if bounds.get(name) != str(value):
            raise ValueError(f"program/oracle policy mismatch: {name}: expected {value}")
    command([args.hl, "check", args.program], args.out, "check", args.seconds_max)
    command([args.hl, "prove", args.program], args.out, "prove", args.seconds_max)
    module = args.out / "front-lex.wasm"
    if args.host is not None:
        binary = command([args.hl, "emit", "--format", "wasm", "--target", "native-jsonl",
                          args.program], args.out, "emit", args.seconds_max)
        module.write_bytes(binary)
    return module


def arguments():
    parser = argparse.ArgumentParser(description=(
        "Compare the bounded front lexer with the actual Rust syntax lexer. No compiler or "
        "oracle builds are performed. Omitting --host explicitly limits coverage to the interpreter; "
        "supplying it also executes emitted WebAssembly on the native host. This is lexer parity, "
        "not compiler bootstrap equivalence. Strict UTF8 input files only. Four deliberate source "
        "mutations must differ from the oracle in every enabled execution mode. Artifacts include "
        "every input and raw result."))
    parser.add_argument("--hl", required=True, type=pathlib.Path)
    parser.add_argument("--oracle", required=True, type=pathlib.Path)
    parser.add_argument("--parse-oracle", type=pathlib.Path,
                        help="compare actual Rust parser AST/diagnostics from source and each successful token stream")
    parser.add_argument("--host", type=pathlib.Path)
    parser.add_argument("--out", required=True, type=pathlib.Path)
    parser.add_argument("--program", type=pathlib.Path, default=PROGRAM)
    parser.add_argument("--fixtures-only", action="store_true",
                        help="focus on permanent seeds and generated mutations; omit tracked sources")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--seconds-max", type=int, default=PROCESS_SECONDS_MAX)
    args = parser.parse_args()
    if args.jobs < 1 or args.seconds_max < 1:
        parser.error("--jobs and --seconds-max must be positive caller bounds")
    for field in ("hl", "oracle", "parse_oracle", "host", "out", "program"):
        value = getattr(args, field)
        if value is not None:
            setattr(args, field, value.resolve())
    return args


def source_mutations():
    return (
        ("column-step", "next_column = next_column + 1", "next_column = next_column + 2", b"a"),
        ("number-threshold", "if value > (number_max - decoded) / radix {",
         "if value >= (number_max - decoded) / radix {", b"18446744073709551615"),
        ("symbol-priority", "if current == '+' and next == '+' { width = 2 }",
         "if current == '+' and next == '+' { width = 1 }", b"++"),
        ("token-kind", "return scan_result(at, token_name, 0, 0, start)",
         "return scan_result(at, token_text, 0, 0, start)", b"abc"),
    )


def mutation_compare(args, mutation):
    name, before, after, source_bytes = mutation
    directory = args.out / "mutations" / name
    directory.mkdir(parents=True)
    original = args.program.read_text()
    assert original.count(before) == 1, f"source mutation anchor changed: {name}"
    program = directory / "mutated.hl"
    program.write_text(original.replace(before, after))
    source = directory / "source.hl"
    source.write_bytes(source_bytes)
    result = {"name": name, "program": pin(program), "source": pin(source),
              "before": before, "after": after}
    write_json(directory / "input.json", result)
    expected = command([args.oracle, source], directory, "oracle", args.seconds_max)
    protocol(expected, len(source_bytes))
    command([args.hl, "check", program], directory, "check", args.seconds_max)
    command([args.hl, "run", program, "--handler", "tokenize", "--arg-file", source],
            directory, "interpreter", args.seconds_max)
    interpreted = finished(directory / "interpreter.stdout")
    (directory / "interpreter.result").write_bytes(interpreted)
    result["interpreter_caught"] = interpreted != expected
    if args.host is not None:
        module = directory / "mutated.wasm"
        module.write_bytes(command([args.hl, "emit", "--format", "wasm", "--target", "native-jsonl",
                                   program], directory, "emit", args.seconds_max))
        command([args.host, "run", "--module", module, "--journal", directory / "journal",
                 "--cwd", directory, "--handler", "compile", "--args",
                 '{"input_path":"source.hl","output_path":"compiled.out"}'],
                directory, "native", args.seconds_max)
        result["native_caught"] = (directory / "compiled.out").read_bytes() != expected
    result["passed"] = result["interpreter_caught"] and result.get("native_caught", True)
    write_json(directory / "result.json", result)
    return result


def main():
    args = arguments()
    module = prepare(args)
    cases = permanent_seeds() + generated_seeds()
    excluded = []
    if not args.fixtures_only:
        tracked, excluded = tracked_sources()
        cases.extend(tracked)
        if excluded:
            write_json(args.out / "excluded-tracked-sources.json", excluded)
            raise ValueError("tracked sources exceed source_bytes_max; corpus narrowing is not permitted")
    for _, source in cases:
        source.decode("utf8")
    inputs = [{"name": name, "source_bytes": len(source), "sha256": digest(source)}
              for name, source in cases]
    manifest = {"scope": "bounded syntax lexer and optional Rust parser interchange",
                "input_domain": "strict UTF8 source files; policy counts UTF8 bytes, text len counts UTF16 units", "source_bytes_max": SOURCE_BYTES_MAX,
                "native_executed": args.host is not None, "tracked_sources_requested": not args.fixtures_only,
                "pins": [pin(path) for path in (args.hl, args.oracle, args.program,
                         pathlib.Path(__file__), ROOT / "scripts/bootstrap-front-oracle.rs",
                         ROOT / "src/syntax/lexer.rs")], "inputs": inputs,
                "excluded_tracked_sources": excluded, "jobs_max": args.jobs,
                "process_seconds_max": args.seconds_max}
    if args.host is not None:
        manifest["pins"].extend([pin(args.host), pin(module)])
    if args.parse_oracle is not None:
        manifest["pins"].extend(pin(path) for path in (args.parse_oracle,
            ROOT / "scripts/bootstrap-front-parse.rs", ROOT / "src/effect.rs",
            ROOT / "src/syntax/mod.rs", ROOT / "src/syntax/ast.rs", ROOT / "src/syntax/parser.rs"))
    manifest["parse_oracle_executed"] = args.parse_oracle is not None
    write_json(args.out / "manifest.json", manifest)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as workers:
        results = list(workers.map(lambda item: compare(item[0], item[1], args, module), enumerate(cases)))
    failures = [result for result in results if not result["passed"]]
    observed = sorted({result["oracle"]["category"] for result in results
                       if result.get("oracle", {}).get("status") == "error"})
    if not failures:
        assert observed == list(ERROR_CATEGORIES), "permanent seeds must cover all error categories"
    summary = {"cases": len(results), "passed": len(results) - len(failures), "failures": failures,
               "native_executed": args.host is not None, "excluded_tracked_sources": excluded,
               "error_categories_observed": observed,
               "parser_interchange_cases": sum("parser" in result for result in results),
               "parser_success_cases": sum(result.get("parser", {}).get("status") == "ok" for result in results),
               "parser_error_cases": sum(result.get("parser", {}).get("status") == "error" for result in results)}
    summary["source_mutations"] = []
    if not failures:
        for mutation in source_mutations():
            checked = mutation_compare(args, mutation)
            summary["source_mutations"].append(checked)
        summary["source_mutations_passed"] = all(item["passed"] for item in summary["source_mutations"])
    else:
        summary["source_mutations_passed"] = False
        summary["source_mutations_skipped"] = "baseline parity failed"
    write_json(args.out / "summary.json", summary)
    mode = "interpreter and native-host WebAssembly" if args.host is not None else "interpreter ONLY; native host NOT executed"
    print(f"bootstrap-front: {summary['passed']}/{len(results)} inputs match actual Rust lexer; {mode}")
    if excluded:
        print(f"bootstrap-front: {len(excluded)} tracked sources exceed source_bytes_max; pinned exclusions in manifest")
    if not summary["source_mutations_passed"]:
        print("bootstrap-front: source mutation checks failed or skipped", file=sys.stderr)
        return 1
    if failures:
        print(f"bootstrap-front: {len(failures)} failures; see {args.out / 'summary.json'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"bootstrap-front: {error}", file=sys.stderr)
        sys.exit(1)
