extern crate harnesslang;

use harnesslang::{ir, syntax};
use std::collections::BTreeMap;
use std::fs;
use std::io::{self, Read, Write};
use syntax::ast::{self, Item, TypeBody};
use syntax::{Diagnostic, Position};

mod actual {
    include!(env!("HL_CHECK_ACTUAL"));
}

const SOURCE_BYTES_MAX: usize = 131072;
const SOURCE_READ_BYTES_MAX: usize = SOURCE_BYTES_MAX + 1;
const OUTPUT_BYTES_MAX: usize = 134218752;
const NODES_MAX: usize = SOURCE_BYTES_MAX + 3;
const ABSENT: u32 = u32::MAX;
const DEPTH_MAX: usize = 64;

fn hex(bytes: &[u8]) -> String {
    use std::fmt::Write;
    let mut out = String::with_capacity(bytes.len() * 2);
    for value in bytes {
        write!(out, "{value:02x}").expect("format a string");
    }
    out
}

fn word(out: &mut Vec<u8>, value: u32) {
    assert!(out.len() + 4 <= OUTPUT_BYTES_MAX);
    out.extend_from_slice(&value.to_le_bytes());
}

fn count(value: usize) -> u32 {
    assert!(value <= NODES_MAX);
    u32::try_from(value).expect("source bounds counts")
}

fn words(out: &mut Vec<u8>, values: &[u32]) {
    for value in values {
        word(out, *value);
    }
}

fn diagnostic(kind: &str, value: &Diagnostic) -> String {
    format!("{kind} {} {} {}", value.at.line, value.at.column, hex(value.message.as_bytes()))
}

fn item_kind(item: &Item) -> u32 {
    match item {
        Item::Const(_) => 11,
        Item::Type(_) => 12,
        Item::Tool(_) => 13,
        Item::Code(_) => 14,
        Item::Wallet(_) => 15,
        Item::Listing(_) => 16,
        Item::Model(_) => 17,
        Item::State(_) => 18,
        Item::Invariant(_) => 19,
        Item::Function(_) => 20,
        Item::Handler(_) => 21,
        Item::Event(_) => 22,
        Item::Hook(_) => 23,
        Item::Spawn(_) => 24,
        Item::Fork(_) => 25,
    }
}

struct Projection<'a> {
    source: &'a ast::Program,
    program: &'a ir::Program,
    tokens: BTreeMap<Position, u32>,
    constants: BTreeMap<String, u32>,
    variants: Vec<u8>,
    fields: Vec<u8>,
    types: Vec<u8>,
}

impl Projection<'_> {
    fn token(&self, at: Position) -> u32 {
        *self.tokens.get(&at).expect("AST position names a token")
    }

    fn bound(&self, value: &ir::Bound) -> [u32; 3] {
        let token = *self.constants.get(&value.name).expect("bound names a declared constant");
        [token, value.value as u32, (value.value >> 32) as u32]
    }

    fn ty(&mut self, value: &ir::Type, depth: usize) {
        assert!(depth < DEPTH_MAX);
        let mut record = [0, ABSENT, ABSENT, 0, 0];
        match value {
            ir::Type::U64 => record[0] = 1,
            ir::Type::Bool => record[0] = 2,
            ir::Type::Text => record[0] = 3,
            ir::Type::Sum(id) => { record[0] = 4; record[1] = count(*id); }
            ir::Type::List { element, capacity } => {
                self.ty(element, depth + 1);
                record[0] = 5;
                record[2..].copy_from_slice(&self.bound(capacity));
            }
            ir::Type::Known(inner) | ir::Type::Maybe(inner) => {
                self.ty(inner, depth + 1);
                record[0] = if matches!(value, ir::Type::Known(_)) { 6 } else { 7 };
            }
            ir::Type::Blob(bound) | ir::Type::Bytes(bound) => {
                record[0] = if matches!(value, ir::Type::Blob(_)) { 8 } else { 9 };
                record[2..].copy_from_slice(&self.bound(bound));
            }
        }
        assert!(self.types.len() / 20 < NODES_MAX);
        words(&mut self.types, &record);
    }

    fn variant_names(&self, id: usize) -> Vec<u32> {
        if id < ir::BUILTIN_SUMS {
            assert_eq!(id, ir::CALL);
            return vec![ABSENT];
        }
        let definition = self.source.items.iter().filter_map(|item| match item {
            Item::Type(value) => Some(value),
            _ => None,
        }).nth(id - ir::BUILTIN_SUMS).expect("sum has a source definition");
        match &definition.body {
            TypeBody::Variants(values) => values.iter().map(|v| self.token(v.name.at)).collect(),
            TypeBody::Values(values) => values.iter().map(|v| self.token(v.at)).collect(),
        }
    }

    fn sums(&mut self) -> Vec<u8> {
        let mut out = Vec::new();
        let definitions: Vec<_> = self.source.items.iter().filter_map(|item| match item {
            Item::Type(value) => Some(value),
            _ => None,
        }).collect();
        assert_eq!(self.program.sums.len(), ir::BUILTIN_SUMS + definitions.len());
        let program = self.program;
        for (id, sum) in program.sums.iter().enumerate() {
            let name = if id < ir::BUILTIN_SUMS { ABSENT } else { self.token(definitions[id - ir::BUILTIN_SUMS].name.at) };
            words(&mut out, &[name, u32::from(sum.kind == ir::SumKind::Text)]);
            if sum.variants.is_empty() { continue; }
            let names = self.variant_names(id);
            assert_eq!(names.len(), sum.variants.len());
            for (variant, name) in sum.variants.iter().zip(names) {
                let first = self.fields.len() / 8;
                for field in &variant.fields {
                    let start = self.types.len() / 20;
                    self.ty(field, 0);
                    words(&mut self.fields, &[count(start), count(self.types.len() / 20 - start)]);
                }
                words(&mut self.variants, &[count(id), name, count(first), count(variant.fields.len())]);
            }
        }
        out
    }

    fn render(source: &ast::Program, program: &ir::Program, tokens: &[syntax::lexer::Lexeme]) -> Vec<u8> {
        let mut state = Projection {
            source, program,
            tokens: tokens.iter().enumerate().map(|(i, token)| (token.at, count(i))).collect(),
            constants: BTreeMap::new(), variants: Vec::new(), fields: Vec::new(), types: Vec::new(),
        };
        let declared: Vec<_> = source.items.iter().filter_map(|item| match item {
            Item::Const(value) => Some(value), _ => None,
        }).collect();
        assert_eq!(declared.len(), program.constants.len());
        let mut constants = Vec::new();
        for (source, value) in declared.iter().zip(&program.constants) {
            assert_eq!(source.name.text, value.name);
            let token = state.token(source.name.at);
            state.constants.insert(value.name.clone(), token);
            words(&mut constants, &[token, value.value as u32, (value.value >> 32) as u32, 0]);
        }
        let sums = state.sums();
        let mut out = b"DCL1".to_vec();
        words(&mut out, &[1, state.token(source.name.at), count(program.constants.len()),
            count(program.sums.len()), count(state.variants.len() / 16),
            count(state.fields.len() / 8), count(state.types.len() / 20)]);
        for section in [&constants, &sums, &state.variants, &state.fields, &state.types] {
            assert!(out.len() + section.len() <= OUTPUT_BYTES_MAX);
            out.extend_from_slice(section);
        }
        out
    }
}

fn render(source: &str) -> (String, &'static str) {
    let tokens = match syntax::lexer::lex(source) {
        Ok(value) => value,
        Err(error) => return (diagnostic("lex_error", &error), "lex_error"),
    };
    let parsed = match syntax::parse(source) {
        Ok(value) => value,
        Err(error) => return (diagnostic("error", &error), "parse_error"),
    };
    for item in &parsed.items {
        let kind = item_kind(item);
        if kind != 11 && kind != 12 {
            return (format!("unsupported check declaration item {kind}"), "unsupported");
        }
    }
    match actual::foundation(&parsed) {
        Ok(program) => (format!("ok {}", hex(&Projection::render(&parsed, &program, &tokens))), "ok"),
        Err(error) => (diagnostic("error", &error), "semantic_error"),
    }
}

fn main() -> Result<(), String> {
    let args: Vec<_> = std::env::args().collect();
    let (input, mode) = match args.as_slice() {
        [_, input] => (input, "check"),
        [_, mode, input] if mode == "tokens" || mode == "phase" => (input, mode.as_str()),
        _ => return Err("usage: bootstrap-check-oracle [tokens|phase] SOURCE".to_owned()),
    };
    let file = fs::File::open(input).map_err(|error| error.to_string())?;
    let mut bytes = Vec::with_capacity(SOURCE_READ_BYTES_MAX);
    file.take(SOURCE_READ_BYTES_MAX as u64).read_to_end(&mut bytes).map_err(|e| e.to_string())?;
    let result = if bytes.len() > SOURCE_BYTES_MAX {
        if mode == "phase" { "bound".to_owned() } else { "bound source_bytes_max".to_owned() }
    }
        else {
            let source = std::str::from_utf8(&bytes).map_err(|_| "source is not UTF8")?;
            match mode {
                "tokens" => token_stream(source),
                "phase" => render(source).1.to_owned(),
                _ => render(source).0,
            }
        };
    io::stdout().write_all(result.as_bytes()).map_err(|error| error.to_string())
}
