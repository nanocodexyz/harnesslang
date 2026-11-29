import argparse
import hashlib
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "scripts/bootstrap-climb-declare-oracle.rs"
CLIMB = ROOT / "src/check/climb.rs"
CHECK = ROOT / "src/check/mod.rs"
PROGRAM = ROOT / "scripts/bootstrap-program-oracle.rs"
UPSTREAM = "0ea6ed9d3736c9289c182cb9e26990d5f6ddfab6"
REFERENCE = {
    "src/check/climb.rs": "568189e1ffbd65f78fa1c140988108f3d677035e37429d7db9875d1b4591a2cf",
    "src/check/mod.rs": "c90f273a2b71404cd64045ab4a838d862379783357d571775dff552944446932",
    "scripts/bootstrap-program-oracle.rs": "2fce8be01f46e3d1d9dc522981ff06372cc09b53910671ffae90c78342ec5e0b",
    "src/syntax/ast.rs": "bf344b22055eb589ef1c1277b17913f25a0f704205610b0f7b62edede4cf077f",
    "src/syntax/mod.rs": "3a23aa1350b743b336add201946e23cdea419e91e492254fbc7ec228281be709",
    "src/syntax/parser.rs": "aff57c52e974bdd401ecd4186c0aa806697d2ccfdfcc1e4062380b98d5b4868d",
    "src/syntax/lexer.rs": "227ebf3f015875ee5a11d52d2275a2286e2c66bcb92ebf4d0437f430146e3f71",
    "src/effect.rs": "767f05d2f2826e13915648355600d6cf74cc3142ea174f07d5be8c3d9872bb73",
}
FUNCTIONS = ("prefix", "collect_block", "collect", "climbs", "declarations", "reserved", "declare")
CONSTANTS = ("PREFIX", "CYCLE_TYPE", "VERDICT_TYPE", "END_TYPE", "ONE", "TWO", "VERDICTS", "ENDS")


def pin(path, raw=None):
    raw = path.read_bytes() if raw is None else raw
    return {"path": str(path), "bytes": len(raw), "lines": raw.count(b"\n"),
            "sha256": hashlib.sha256(raw).hexdigest()}


def verify(pins):
    for value in pins:
        if pin(pathlib.Path(value["path"])) != value:
            raise ValueError("consumed source changed: " + value["path"])


def extract(text, pattern, label, path, entities):
    matches = list(re.finditer(pattern, text, re.M | re.S))
    if len(matches) != 1:
        raise ValueError("missing or ambiguous extraction: " + label)
    value = matches[0]
    raw = value.group().encode("utf8")
    start = len(text[:value.start()].encode("utf8"))
    entities.append({"name": label, "path": str(path.relative_to(ROOT)), "start": start,
                     "end": start + len(raw), "start_line": text[:value.start()].count("\n") + 1,
                     "end_line": text[:value.end()].count("\n") + 1,
                     "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    return value.group()


def function(text, name, path, entities):
    return extract(text, r"^(?:pub )?fn " + re.escape(name) + r"\b[^\n]*.*?^}", name, path, entities)


def replace_once(text, old, new, adapters, label):
    if text.count(old) != 1:
        raise ValueError("missing or ambiguous transport anchor: " + label)
    adapters.append({"name": label, "before": old, "after": new})
    return text.replace(old, new)


def actual_source(inputs, entities):
    climb, check = inputs[CLIMB].decode("utf8"), inputs[CHECK].decode("utf8")
    parts = [extract(check, r"^type Checked<T>[^\n]*", "Checked", CHECK, entities)]
    parts.extend(function(check, name, CHECK, entities) for name in ("error", "quoted"))
    for name in CONSTANTS:
        parts.append(extract(climb, r"^(?:pub )?const " + name + r"\b.*?;", name, CLIMB, entities))
    parts.extend(function(climb, name, CLIMB, entities) for name in FUNCTIONS)
    return "\n\n".join(parts)


def projection_source(inputs, entities, adapters):
    text = inputs[PROGRAM].decode("utf8")
    source = function(text, "hex", PROGRAM, entities) + "\n\n"
    source += extract(text, r"^const ABSENT:.*?(?=^fn render\(source: &str\))",
                      "actual program AST projection and diagnostic", PROGRAM, entities)
    source = replace_once(source, "    entries: Vec<(Position, u32)>,", "    entries: Vec<(Position, u32)>,\n    names: Vec<Option<(u8, String)>>,", adapters, "name payload storage")
    source = replace_once(source, "        Self { entries }", """        let names = tokens.iter().map(|value| match &value.token {
            Token::Name(text) => Some((1, text.clone())),
            Token::Text(text) => Some((3, text.clone())),
            _ => None,
        }).collect();
        Self { entries, names }""", adapters, "actual token name payloads")
    source = replace_once(source, "            .binary_search_by_key(&position, |(position, _)| *position)\n            .map(|index| self.entries[index].1)", "            .iter().position(|(at, _)| *at == position)\n            .map(|index| self.entries[index].1)", adapters, "first positional byte offset")
    source = replace_once(source, "            .binary_search_by_key(&position, |(position, _)| *position)", "            .iter().position(|(at, _)| *at == position)", adapters, "first positional token index")
    anchor = "    fn at(&self, position: Position) -> u32 {"
    methods = """    fn named_index(&self, name: &Name) -> Option<u32> {
        self.entries.iter().zip(&self.names).position(|((at, _), text)| {
            *at == name.at && text.as_ref().is_some_and(|(_, text)| text == &name.text)
        }).map(|index| u32::try_from(index).expect("merged token indexes fit u32"))
    }

    fn at_name(&self, name: &Name) -> u32 {
        let index = self.entries.iter().zip(&self.names).position(|((at, _), text)| {
            *at == name.at && text.as_ref().is_some_and(|(kind, text)| *kind == 1 && text == &name.text)
        }).expect("AST type name has an actual Name token");
        self.entries[index].1
    }

"""
    source = replace_once(source, anchor, methods + anchor, adapters, "name identity lookup")
    for name, count in (("name", 1), ("capacity", 2), ("bytes", 1)):
        old = "self.tokens.at(" + name + ".at)"
        if source.count(old) != count:
            raise ValueError("type arena name transport changed: " + name)
        adapters.append({"name": "type arena " + name, "before": old,
                         "after": "self.tokens.at_name(" + name + ")", "occurrences": count})
        source = source.replace(old, "self.tokens.at_name(" + name + ")")
    source = replace_once(source, "        let index = self.tokens.index(name.at);", "        let index = self.tokens.named_index(name).unwrap_or_else(|| self.tokens.index(name.at));", adapters, "name event canonical identity")
    return source


def source_paths():
    return sorted({pathlib.Path(__file__).resolve(), TEMPLATE, CLIMB, CHECK, PROGRAM,
                   ROOT / "src/effect.rs", *(ROOT / "src/syntax").glob("*.rs")})


def generate(inputs, source_bytes_max=131072):
    entities, adapters = [], []
    for name, expected in REFERENCE.items():
        if hashlib.sha256(inputs[ROOT / name]).hexdigest() != expected:
            raise ValueError("pinned upstream source differs: " + name)
    source = inputs[TEMPLATE].decode("utf8")
    source = source.replace("const SOURCE_BYTES_MAX: usize = 131072;", "const SOURCE_BYTES_MAX: usize = " + str(source_bytes_max) + ";")
    for marker, value in (("HL_CLIMB_DECLARE_ACTUAL", actual_source(inputs, entities)),
                          ("HL_CLIMB_DECLARE_PROJECTION", projection_source(inputs, entities, adapters))):
        old = 'include!(env!("' + marker + '"));'
        if source.count(old) != 1:
            raise ValueError("source include absent or ambiguous: " + marker)
        source = source.replace(old, value)
    for marker, path in (("HL_EFFECT_PATH", ROOT / "src/effect.rs"), ("HL_SYNTAX_PATH", ROOT / "src/syntax/mod.rs")):
        source = source.replace('"' + marker + '"', json.dumps(str(path)))
    return source.encode("utf8"), entities, adapters


def main():
    parser = argparse.ArgumentParser(description="Generate actual unchanged Rust Climb declare oracle SOURCE ONLY; no compile or execution mode.")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--manifest", type=pathlib.Path, required=True)
    parser.add_argument("--profile", choices=("tiny", "full"), default="full")
    args = parser.parse_args()
    source_bytes_max = 4096 if args.profile == "tiny" else 131072
    composed_source_bytes_max = 2 * source_bytes_max + 1
    inputs = {path: path.read_bytes() for path in source_paths()}
    pins = [pin(path, raw) for path, raw in inputs.items()]
    outputs = [args.out.resolve(), args.manifest.resolve()]
    if len(set(outputs)) != len(outputs) or set(outputs) & set(inputs):
        raise ValueError("outputs overlap each other or consumed source")
    for path in outputs:
        if path.exists():
            raise ValueError("refusing to replace evidence: " + str(path))
    verify(pins)
    source, entities, adapters = generate(inputs, source_bytes_max)
    verify(pins)
    for path in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
    with outputs[0].open("xb") as stream:
        stream.write(source)
    generated = pin(outputs[0])
    verify(pins + [generated])
    manifest = {"kind": "actual unchanged Rust Climb declare source oracle", "upstream_commit": UPSTREAM,
                "source_ready_only": True, "oracle_build": None, "oracle_execution": None,
                "full_checker": False, "boundary": "actual declare only; no expand/lower/checker passes",
                "scope": "production parser-reachable AST; Inlined never parser-produced",
                "wire": "none; some TOKENS_HEX EVENTS_HEX; lex_error|error LINE COLUMN MESSAGE_HEX; bound dc_source_bytes_max|dc_generated_source_bytes_max",
                "transport": "original tokens including End, then generated tokens including End; generated positions first climb.at; canonical first name payload+position, TypeArena names require Name kind, and first positional token; original events unchanged",
                "profile": args.profile,
                "oracle_resource_qualified": False,
                "resource_note": "Generated source budget checked only after actual unchanged declare; source-only oracle is NOT resource-qualified",
                "capacities": {"source_bytes_max": source_bytes_max, "generated_source_bytes_max": source_bytes_max,
                               "composed_source_bytes_max": composed_source_bytes_max,
                               "output_bytes_max": (composed_source_bytes_max + 1) * 1024,
                               "merged_token_bytes_max": 2 * (source_bytes_max * 21 + 13)},
                "inputs": pins, "generated": generated, "extracted_entities": entities,
                "projection_transport_adapters": adapters,
                "counts": {"generated_rust_lines": source.count(b"\n"),
                           "extracted_input_bytes": sum(row["bytes"] for row in entities),
                           "unchanged_declare_dependency_bytes": sum(row["bytes"] for row in entities if row["path"] != "scripts/bootstrap-program-oracle.rs"),
                           "extracted_entities": len(entities), "projection_adapter_groups": len(adapters)},
                "claims": "Static source extraction and transport construction only; NOT compiled, executed, semantic parity, or performance evidence"}
    with outputs[1].open("x") as stream:
        stream.write(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
    print("bootstrap-climb-declare-oracle: SOURCE ONLY; " + str(len(entities)) + " exact extractions")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("bootstrap-climb-declare-oracle: " + str(error), file=sys.stderr)
        sys.exit(1)
