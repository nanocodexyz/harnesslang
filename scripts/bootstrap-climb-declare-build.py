import argparse
import hashlib
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE_SHA = "0ea6ed9d3736c9289c182cb9e26990d5f6ddfab6"
PROGRAM_PARTS = ("parse-expr.hl", "parse-type.hl", "parse-common.hl", "parse-stmt.hl", "parse-program.hl")
CLIMB_PARTS = ("declare-common.hl", "declare-traverse.hl", "declare-generate.hl", "declare-transport.hl", "declare-merge.hl", "declare-entry.hl")
BUILDER = ROOT / "scripts/bootstrap-program-build.py"
LEXER = ROOT / "compiler/front/lex.hl"
PROFILES = {"tiny": 4096, "full": 131072}


def pin(path, data):
    return {"path": str(path), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def replace_constant(source, name, value):
    pattern = r"^const " + re.escape(name) + r": u64 = [0-9]+$"
    source, count = re.subn(pattern, "const " + name + ": u64 = " + str(value), source, flags=re.M)
    if count != 1:
        raise ValueError("absent or ambiguous profile constant: " + name)
    return source


def profile_constants(bound):
    parser_source = 2 * bound + 1
    tokens = parser_source + 1
    token_bytes = 21 * parser_source + 13
    encoded = 3 + 2 * token_bytes
    nodes, edges = 32 * tokens, 16 * tokens
    arena = 16 + nodes + edges
    output = tokens * 1024
    values = {"dc_source_bytes_max": bound, "dc_visits_max": output // 12 + 1,
              "pg_tokens_bytes_max": token_bytes, "pg_tokens_max": tokens,
              "pg_output_bytes_max": output, "pg_wire_text_bytes_max": 2 * output,
              "pg_result_bytes_max": 3 + 2 * output,
              "pg_transport_text_bytes_max": 2 * (3 + 2 * output),
              "pg_message_bytes_max": 2 * parser_source + 1024,
              "ex_source_bytes_max": parser_source, "ex_tokens_max": tokens,
              "ex_input_bytes_max": encoded, "ex_input_conversion_bytes_max": 3 * encoded,
              "ex_offsets_bytes_max": 4 * tokens, "ex_nodes_bytes_max": nodes,
              "ex_edges_bytes_max": edges, "ex_arena_bytes_max": arena,
              "ex_result_bytes_max": 3 + 2 * arena, "ex_visits_max": 64 * tokens,
              "ty_source_bytes_max": parser_source, "ty_source_positions_max": tokens,
              "ty_encoded_bytes_max": encoded, "ty_encoded_conversion_bytes_max": 3 * encoded,
              "ps_visits_max": 8 * tokens, "lx_source_bytes_max": parser_source,
              "lx_source_conversion_bytes_max": 3 * parser_source,
              "lx_tokens_bytes_max": token_bytes, "lx_result_bytes_max": encoded}
    result_bytes = 6 + 2 * token_bytes + 2 * output
    if 2 * result_bytes >= 4294967295:
        raise ValueError("profile response cannot be addressed by u32 transport")
    return values, result_bytes


def source_module(path, data):
    namespace = {"__file__": str(path), "__name__": "climb_source_composer"}
    exec(compile(data, str(path), "exec"), namespace)
    return namespace


def input_paths():
    return [pathlib.Path(__file__).resolve(), BUILDER, LEXER,
            *(ROOT / "compiler/front" / name for name in PROGRAM_PARTS),
            *(ROOT / "compiler/climb" / name for name in CLIMB_PARTS)]


def compose(inputs, bound):
    builder = source_module(BUILDER, inputs[BUILDER])
    texts = [inputs[ROOT / "compiler/front" / name].decode() for name in PROGRAM_PARTS]
    lexer = inputs[LEXER].decode()
    lexer = lexer[lexer.index("const "):lexer.index("\non tokenize(")]
    lexer = re.sub(r"^tool [^\n]*\n", "", lexer, flags=re.M)
    lexer = builder["namespace"](lexer, "lx_")
    entry = builder["entry_source"]().split("\nfn pg_result_hex", 1)[0]
    parts = ["harness climb_declare\n", "const pg_result_bytes_max: u64 = 268437507\n",
             builder["expression_source"](texts[0]), builder["type_source"](texts[1]),
             *texts[2:], lexer, entry,
             *(inputs[ROOT / "compiler/climb" / name].decode() for name in CLIMB_PARTS)]
    source = "\n".join(parts)
    for alias in ("ex_tokens_bytes_max", "ty_tokens_bytes_max"):
        source = builder["replace_once"](source, "const " + alias + ": u64 = 2752525\n", "")
        source = re.sub(r"\b" + alias + r"\b", "pg_tokens_bytes_max", source)
    constants, result_bytes = profile_constants(bound)
    for name, value in constants.items():
        source = replace_constant(source, name, value)
    source += "\nconst dc_result_bytes_max: u64 = " + str(result_bytes) + "\n"
    source = builder["ordered_functions"](source)
    handlers = '''
on declare(input: text) -> text { return dc_declare(input) }

on compile(input_path: text, output_path: text) -> text {
  match read_file(input_path) {
    ok(input) => {
      let result = dc_declare(input)
      match write_bytes(output_path, dc_result_hex(result)) {
        ok(written) => { return written }
        failed(error) => { return error }
      }
    }
    failed(error) => { return error }
  }
}
'''
    return (source + handlers).encode()


def main():
    parser = argparse.ArgumentParser(description="Compose Climb declaration prepass source only. Executes no compiler, oracle or runtime.")
    parser.add_argument("--profile", choices=PROFILES, required=True)
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--manifest", type=pathlib.Path, required=True)
    args = parser.parse_args()
    inputs = {path: path.read_bytes() for path in input_paths()}
    outputs = [args.out.resolve(), args.manifest.resolve()]
    if len(set(outputs)) != 2 or any(path in inputs for path in outputs):
        raise ValueError("output overlaps another output or source input")
    if any(path.exists() for path in outputs):
        raise ValueError("refusing to replace existing evidence")
    bound = PROFILES[args.profile]
    source = compose(inputs, bound)
    for path, data in inputs.items():
        if path.read_bytes() != data:
            raise ValueError("consumed input changed: " + str(path))
    manifest = {"kind": "source composition only", "source_ready_only": True,
                "semantic_executions": 0, "source_sha": SOURCE_SHA, "profile": args.profile,
                "input_bytes_max": bound, "generated_declaration_bytes_max": bound,
                "parser_source_policy_bytes": 2 * bound + 1,
                "parser_policy_derivation": "two independently admitted B-byte streams plus one retained End record",
                "wire": "none | some merged_tokens_hex canonical_ast_events_hex | diagnostic",
                "canonical_prefix_changed": False, "expand_lower_implemented": False,
                "candidate_pipeline": "existing HL lex -> existing pg_parse -> dc_collect -> dc_generate -> existing HL lex/pg_parse -> merged tokens/references -> dc_merge",
                "inputs": [pin(path.relative_to(ROOT), data) for path, data in inputs.items()],
                "output": pin(outputs[0], source)}
    for path in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
    outputs[0].write_bytes(source)
    outputs[1].write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print("SOURCE ONLY " + args.profile + ": " + str(len(source)) + " composed bytes; zero semantic executions")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("bootstrap-climb-declare-build: " + str(error), file=sys.stderr)
        sys.exit(1)
