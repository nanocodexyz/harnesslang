import argparse
import hashlib
import json
import pathlib
import re
import sys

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


def pure_source(path):
    source = path.read_text()
    source = source[source.index("const "):source.index("\nfn parse(input:")]
    return re.sub(r"^tool [^\n]*\n", "", source, flags=re.MULTILINE)


def namespace(source, prefix):
    names = set(re.findall(r"^(?:const|fn|type) ([A-Za-z_][A-Za-z_0-9]*)", source, re.MULTILINE))
    for declaration in re.findall(r"^type [^\n]+", source, re.MULTILINE):
        names.update(re.findall(r"(?:=|\|)\s*([A-Za-z_][A-Za-z_0-9]*)\(", declaration))
    return IDENTIFIER_OR_LITERAL.sub(lambda match: prefix + match[0] if match[0] in names else match[0], source)


def expression_source(path):
    source = pure_source(path)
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
    source = replace_once(source, "return arena_result(result, nodes, edges)", "return pg_piece_ok(current, arena_result(result, nodes, edges))")
    return namespace(source, "ex_")


def type_source(path):
    source = pure_source(path)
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
    body = replace_once(body, "return arena_result(nodes, checked)", "return pg_piece_ok(pg_index_of(offsets, at), arena_result(nodes, checked))")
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
    pg_passed(end, events) => {
      let checked = ex_expect(end + 1 == len(offsets) / pg_word_bytes, end)
      let ignored = ex_expect(pg_kind(tokens, offsets, checked) == 5, checked)
      return "ok " ++ hex_of(events)
    }
  }
}

on parse(input: text) -> text { return pg_parse(input) }

on compile(input_path: text, output_path: text) -> text {
  match read_file(input_path) {
    ok(input) => {
      let result = pg_parse(input)
      let encoded: bytes<pg_result_bytes_max> = bytes_of(result)
      match write_bytes(output_path, hex_of(encoded)) {
        ok(written) => { return written }
        failed(error) => { return error }
      }
    }
    failed(error) => { return error }
  }
}
'''


def main():
    parser = argparse.ArgumentParser(description="Link unchanged expression/type grammar functions with whole-program source fragments.")
    parser.add_argument("--out", required=True, type=pathlib.Path)
    parser.add_argument("--manifest", required=True, type=pathlib.Path)
    args = parser.parse_args()
    paths = [ROOT / "compiler/front" / name for name in ("parse-expr.hl", "parse-type.hl", "parse-common.hl", "parse-stmt.hl", "parse-program.hl")]
    for output in (args.out, args.manifest):
        if output.exists():
            raise ValueError(f"refusing to replace existing output: {output}")
        output.parent.mkdir(parents=True, exist_ok=True)
    parts = ["harness front_parse_program\n", "const pg_result_bytes_max: u64 = 268437507\n",
        expression_source(paths[0]), type_source(paths[1]), *(path.read_text() for path in paths[2:]), entry_source()]
    source = "\n".join(parts)
    args.out.write_text(source)
    pins = [{"path": str(path.relative_to(ROOT)), "bytes": path.stat().st_size,
             "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in [pathlib.Path(__file__), *paths]]
    args.manifest.write_text(json.dumps({"kind": "source composition, no parser execution", "inputs": pins,
        "output": {"path": str(args.out), "bytes": len(source.encode()), "sha256": hashlib.sha256(source.encode()).hexdigest()},
        "reused_expression_type_grammar_changes": False, "adaptations": ["namespace pure functions without rewriting literals", "prefix cursor/depth and AST bytes result", "retain expression name-error contexts", "compose fixed field-order AST event grammar"]}, indent=2, sort_keys=True) + "\n")
    print(f"bootstrap program source: {len(source.encode())} bytes")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print(f"bootstrap-program-build: {error}", file=sys.stderr)
        sys.exit(1)
