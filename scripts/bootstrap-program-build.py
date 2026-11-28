import argparse
import hashlib
import json
import pathlib
import re
import sys
import os
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
IDENTIFIER_OR_LITERAL = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b[A-Za-z_][A-Za-z_0-9]*\b''')


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"composition anchor must occur once: {old!r}")
    return source.replace(old, new)


def rewrite_function(source, name, old, new):
    marker = "fn " + name + "("
    start = source.index(marker)
    end = source.find("\nfn ", start + len(marker))
    if end == -1:
        end = len(source)
    return source[:start] + replace_once(source[start:end], old, new) + source[end:]


def pure_source(source):
    source = source[source.index("const "):source.index("\nfn parse(input:")]
    return re.sub(r"^tool [^\n]*\n", "", source, flags=re.MULTILINE)


def namespace(source, prefix):
    names = set(re.findall(r"^(?:const|fn|type) ([A-Za-z_][A-Za-z_0-9]*)", source, re.MULTILINE))
    for declaration in re.findall(r"^type [^\n]+", source, re.MULTILINE):
        names.update(re.findall(r"(?:=|\|)\s*([A-Za-z_][A-Za-z_0-9]*)\(", declaration))
    return IDENTIFIER_OR_LITERAL.sub(lambda match: prefix + match[0] if match[0] in names else match[0], source)


def expression_source(source):
    source = pure_source(source)
    source = rewrite_function(source, "arena_result", ") -> text {", ") -> bytes<arena_bytes_max> {")
    source = replace_once(source, '  return "ok " ++ hex_of(out)', "  return out")
    source = rewrite_function(source, "step_primary", "return rejection(second_at, error_name)", "return rejection(second_at, 11)")
    source = replace_once(source, "return rejection(field_at, error_name)", "return rejection(field_at, 12)")
    source = rewrite_function(source, "step_call_suffix", "return rejection(next_at, error_name)", "return rejection(next_at, 13)")
    source = rewrite_function(source, "step_call_suffix", "return rejection(second_at, error_name)", "return rejection(second_at, 14)")
    source = rewrite_function(source, "step_call_field", "return rejection(next_at, error_name)", "return rejection(next_at, 15)")
    source = replace_once(source, "fn parse_tokens(tokens: bytes<tokens_bytes_max>) -> text {\n  let offsets = token_offsets(tokens)",
        "fn parse_prefix(tokens: bytes<tokens_bytes_max>, offsets: bytes<tokens_bytes_max>, start: u64, initial_depth: u64) -> pg_piece {")
    source = rewrite_function(source, "parse_prefix", "  var current = 0", "  var current = start")
    source = rewrite_function(source, "parse_prefix", "  var depth = 0", "  var depth = initial_depth")
    source = replace_once(source, "return failure(tokens, change_word(change, word_bytes), category)",
        "return pg_piece_bad(change_word(change, word_bytes), category, 0)")
    for value in ("frames", "visits"):
        source = replace_once(source, f'return "bound parser {value}"', f'return pg_piece_bound("bound parser {value}")')
    source = replace_once(source, "depth = expect(depth == 0, depth)", "depth = expect(depth == initial_depth, depth)")
    source = replace_once(source, "  if tokens[at] != token_end { return failure(tokens, at, error_trailing) }\n", "")
    source = replace_once(source, "return arena_result(result, nodes, edges)", "return pg_piece_ok(current, hex_of(arena_result(result, nodes, edges)))")
    return namespace(source, "ex_")


def type_source(source):
    source = pure_source(source)
    source = rewrite_function(source, "arena_result", ") -> text {", ") -> bytes<arena_bytes_max> {")
    source = replace_once(source, '  return "ok " ++ hex_of(slice(out, checked, len(out)))', "  return slice(out, checked, len(out))")
    source = replace_once(source, "fn parse_tokens(tokens: bytes<tokens_bytes_max>) -> text {",
        "fn parse_prefix(tokens: bytes<tokens_bytes_max>, offsets: bytes<tokens_bytes_max>, start: u64, initial_depth: u64) -> pg_piece {")
    source = rewrite_function(source, "parse_prefix", "  var at = 0", "  var at = pg_at(tokens, offsets, start)")
    source = replace_once(source, "  loop depth below nesting_depth_max while not complete {",
        "  loop depth below nesting_depth_max while not complete {\n    if initial_depth + depth >= nesting_depth_max { return pg_piece_bad(at, error_depth, 0) }")
    marker = source.index("fn parse_prefix(")
    body = source[marker:]
    body = re.sub(r"return failure\(tokens, ([A-Za-z_]+), ([A-Za-z_]+)\)", r"return pg_piece_bad(\1, \2, 0)", body)
    body = replace_once(body, "  if tokens[at] != token_end { return pg_piece_bad(at, error_trailing, 0) }\n", "")
    body = replace_once(body, "return arena_result(nodes, checked)", "return pg_piece_ok(pg_index_of(offsets, at), hex_of(arena_result(nodes, checked)))")
    return namespace(source[:marker] + body, "ty_")


def entry_source():
    return '''
fn pg_parse(input: text) -> text {
  let limits = pg_limits()
  let invalid = ty_envelope(input)
  if invalid != "" { return invalid }
  let tokens: bytes<pg_tokens_bytes_max> = bytes_of_hex(after(input, " "))
  let token_error = ty_canonical_tokens(tokens)
  if token_error != "" { return token_error }
  let offsets = ex_token_offsets(tokens)
  match pg_program(tokens, offsets) {
    pg_failed(message) => { return message }
    pg_passed(end, events_hex) => {
      let events: bytes<pg_output_bytes_max> = bytes_of_hex(events_hex)
      let checked = ex_expect(end + 1 == len(offsets) / pg_word_bytes, end)
      let ignored = ex_expect(pg_kind(tokens, offsets, checked) == 5, checked)
      return "ok " ++ hex_of(events)
    }
  }
}

fn pg_result_hex(result: text) -> text {
  let encoded: bytes<pg_result_bytes_max> = bytes_of(result)
  return hex_of(encoded)
}

on parse(input: text) -> text { return pg_parse(input) }

on compile(input_path: text, output_path: text) -> text {
  match read_file(input_path) {
    ok(input) => {
      let result = pg_parse(input)
      match write_bytes(output_path, pg_result_hex(result)) {
        ok(written) => { return written }
        failed(error) => { return error }
      }
    }
    failed(error) => { return error }
  }
}
'''


def ordered_functions(source):
    records = []
    remainder = []
    previous = 0
    for match in re.finditer(r"^fn ([A-Za-z_][A-Za-z_0-9]*)\(", source, re.MULTILINE):
        start = match.start()
        if start < previous:
            raise ValueError("nested pure function declaration")
        remainder.append(source[previous:start])
        depth = 0
        end = None
        for token in re.finditer(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[{}]", source[match.end():]):
            value = token[0]
            if value == "{":
                depth += 1
            elif value == "}":
                depth -= 1
                if depth == 0:
                    end = match.end() + token.end()
                    break
        if end is None:
            raise ValueError("unclosed pure function: " + match[1])
        records.append((match[1], source[start:end]))
        previous = end
    remainder.append(source[previous:])
    names = {name for name, _ in records}
    if len(names) != len(records):
        raise ValueError("duplicate pure function declaration")
    dependencies = {}
    for name, body in records:
        body = IDENTIFIER_OR_LITERAL.sub(lambda m: '""' if m[0].startswith(('"', "'")) else m[0], body)
        dependencies[name] = set(re.findall(r"\b([A-Za-z_][A-Za-z_0-9]*)\s*\(", body)) & names - {name}
        if re.search(r"\b" + re.escape(name) + r"\s*\(", body[body.index("{") + 1:]):
            raise ValueError("recursive pure function: " + name)
    ordered = []
    emitted = set()
    while len(ordered) < len(records):
        ready = [(name, body) for name, body in records if name not in emitted and dependencies[name] <= emitted]
        if not ready:
            raise ValueError("cyclic pure function dependencies")
        for name, body in ready:
            ordered.append(body)
            emitted.add(name)
    return "\n".join(remainder + ordered)


def frozen_pin(path, data):
    return {"path": str(path), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def verify_unchanged(inputs):
    for path, data in inputs.items():
        if path.read_bytes() != data:
            raise ValueError("build input changed: " + str(path))


def compile_oracle(destination):
    paths = [ROOT / name for name in ("scripts/bootstrap-program-oracle.rs", "src/effect.rs",
             "src/syntax/mod.rs", "src/syntax/ast.rs", "src/syntax/lexer.rs", "src/syntax/parser.rs")]
    inputs = {path: path.read_bytes() for path in paths}
    if destination.exists():
        raise ValueError("refusing to replace existing oracle: " + str(destination))
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = ["rustc", "--edition=2024", "-O", str(paths[0]), "-o", str(destination)]
    environment = dict(os.environ, RUSTUP_TOOLCHAIN="1.99.0", SHIPPY_REMOTE_BUILD="0")
    verify_unchanged(inputs)
    result = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True, timeout=600)
    destination.with_suffix(".stdout").write_bytes(result.stdout)
    destination.with_suffix(".stderr").write_bytes(result.stderr)
    record = {"command": command, "returncode": result.returncode,
              "inputs": [frozen_pin(path, data) for path, data in inputs.items()]}
    destination.with_suffix(".build.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    verify_unchanged(inputs)
    if result.returncode != 0:
        raise ValueError("actual Rust oracle build failed: " + str(destination.with_suffix(".stderr")))
    record["executable"] = frozen_pin(destination, destination.read_bytes())
    return record


def main():
    parser = argparse.ArgumentParser(description="Link expression/type grammar with whole-program fragments; optionally build the pinned Rust oracle.")
    parser.add_argument("--out", required=True, type=pathlib.Path)
    parser.add_argument("--manifest", required=True, type=pathlib.Path)
    parser.add_argument("--oracle", type=pathlib.Path)
    args = parser.parse_args()
    args.out, args.manifest = args.out.resolve(), args.manifest.resolve()
    paths = [ROOT / "compiler/front" / name for name in ("parse-expr.hl", "parse-type.hl", "parse-common.hl", "parse-stmt.hl", "parse-program.hl")]
    inputs = {path: path.read_bytes() for path in [pathlib.Path(__file__).resolve(), *paths]}
    for output in (args.out, args.manifest):
        if output.exists():
            raise ValueError(f"refusing to replace existing output: {output}")
        output.parent.mkdir(parents=True, exist_ok=True)
    texts = [inputs[path].decode("utf8") for path in paths]
    parts = ["harness front_parse_program\n", "const pg_result_bytes_max: u64 = 268437507\n",
        expression_source(texts[0]), type_source(texts[1]), *texts[2:], entry_source()]
    combined = "\n".join(parts)
    for alias in ("ex_tokens_bytes_max", "ty_tokens_bytes_max"):
        combined = replace_once(combined, "const " + alias + ": u64 = 2752525\n", "")
        combined = re.sub(r"\b" + alias + r"\b", "pg_tokens_bytes_max", combined)
    handler_start = combined.index("\non parse(input:")
    source = (ordered_functions(combined[:handler_start]) + combined[handler_start:]).encode("utf8")
    verify_unchanged(inputs)
    args.out.write_bytes(source)
    oracle_build = compile_oracle(args.oracle.resolve()) if args.oracle is not None else None
    verify_unchanged(inputs)
    pins = [dict(frozen_pin(path.relative_to(ROOT), data)) for path, data in inputs.items()]
    manifest = {"kind": "source composition, no parser execution", "inputs": pins,
        "output": frozen_pin(args.out, source), "oracle_build": oracle_build,
        "reused_expression_type_grammar_changes": False,
        "adaptations": ["namespace pure functions without rewriting literals", "prefix cursor/depth and AST bytes result",
                        "retain expression name-error contexts", "compose fixed field-order AST event grammar",
                        "hex text at sum boundaries, bounded bytes in pure function locals",
                        "stable pure-function dependency ordering"]}
    args.manifest.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print(f"bootstrap program source: {len(source)} bytes")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"bootstrap-program-build: {error}", file=sys.stderr)
        sys.exit(1)
