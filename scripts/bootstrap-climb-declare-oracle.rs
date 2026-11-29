#![allow(dead_code)]

#[path = "HL_EFFECT_PATH"]
mod effect;
#[path = "HL_SYNTAX_PATH"]
mod syntax;

use std::fs;
use std::io::{self, Read, Write};
use syntax::ast::*;
use syntax::{Diagnostic, Position};

const SOURCE_BYTES_MAX: usize = 131072;
const SOURCE_READ_BYTES_MAX: usize = SOURCE_BYTES_MAX + 1;
const COMPOSED_SOURCE_BYTES_MAX: usize = 2 * SOURCE_BYTES_MAX + 1;
const OUTPUT_BYTES_MAX: usize = (COMPOSED_SOURCE_BYTES_MAX + 1) * 1024;
const PROJECTION_EVENTS_PER_TOKEN_MAX: usize = 1024;
const TOKEN_HEADER_BYTES_POLICY: usize = 13;
const TOKEN_BYTES_PER_SOURCE_BYTE: usize = TOKEN_HEADER_BYTES_POLICY + 8;
const MERGED_TOKEN_BYTES_MAX: usize = 2 * (SOURCE_BYTES_MAX * TOKEN_BYTES_PER_SOURCE_BYTE + TOKEN_HEADER_BYTES_POLICY);

mod actual {
    use std::collections::BTreeMap;
    use crate::syntax::ast::{self, Block, Climb, Item, Name, Rule, Stmt};
    use crate::syntax::parser::Parser;
    use crate::syntax::{Diagnostic, Position, lexer};

include!(env!("HL_CLIMB_DECLARE_ACTUAL"));

    pub fn transport(source: &ast::Program) -> Result<Option<(ast::Program, Vec<lexer::Lexeme>)>, Diagnostic> {
        let declared = declare(source)?;
        let Some(program) = declared else { return Ok(None); };
        let found = climbs(source);
        let first = found.first().expect("Some declarations have a climb");
        let text = declarations(&found);
        if text.len() > super::SOURCE_BYTES_MAX {
            return Err(Diagnostic::new(first.at, "bound dc_generated_source_bytes_max"));
        }
        let mut tokens = lexer::lex(&text).expect("actual generated declarations lex");
        tokens.iter_mut().for_each(|token| token.at = first.at);
        Ok(Some((program, tokens)))
    }
}

include!(env!("HL_CLIMB_DECLARE_PROJECTION"));

fn merged_token_bytes(tokens: &[syntax::lexer::Lexeme]) -> Vec<u8> {
    use syntax::lexer::Token;
    let mut bytes = Vec::new();
    for value in tokens {
        let (kind, payload) = match &value.token {
            Token::Name(value) => (1u8, value.as_bytes().to_vec()),
            Token::Number(value) => (2, value.to_le_bytes().to_vec()),
            Token::Text(value) => (3, value.as_bytes().to_vec()),
            Token::Symbol(value) => (4, value.text().as_bytes().to_vec()),
            Token::End => (5, Vec::new()),
        };
        bytes.push(kind);
        for word in [value.at.line, value.at.column, u32::try_from(payload.len()).unwrap()] {
            bytes.extend_from_slice(&word.to_le_bytes());
        }
        bytes.extend_from_slice(&payload);
    }
    assert!(bytes.len() <= MERGED_TOKEN_BYTES_MAX);
    bytes
}

fn render(source: &str) -> String {
    let mut tokens = match syntax::lexer::lex(source) {
        Ok(tokens) => tokens,
        Err(error) => return diagnostic("lex_error", &error),
    };
    let source = match syntax::parser::Parser::new(&tokens).program() {
        Ok(source) => source,
        Err(error) => return diagnostic("error", &error),
    };
    let (status, declared) = match actual::transport(&source) {
        Ok(None) => return "none".to_owned(),
        Ok(Some((program, generated))) => {
            tokens.extend(generated);
            ("some", Some(program))
        }
        Err(error) if error.message == "bound dc_generated_source_bytes_max" => return error.message,
        Err(error) => return diagnostic("error", &error),
    };
    let events = Projection::render(declared.as_ref().unwrap_or(&source), &tokens);
    format!("{status} {} {}", hex(&merged_token_bytes(&tokens)), hex(&events))
}

fn main() -> Result<(), String> {
    let arguments: Vec<_> = std::env::args().collect();
    let [_, path] = arguments.as_slice() else {
        return Err("usage: bootstrap-climb-declare-oracle SOURCE".to_owned());
    };
    let file = fs::File::open(path).map_err(|error| format!("input open: {error}"))?;
    let mut bytes = Vec::with_capacity(SOURCE_READ_BYTES_MAX);
    file.take(SOURCE_READ_BYTES_MAX as u64).read_to_end(&mut bytes)
        .map_err(|error| format!("input read: {error}"))?;
    let result = if bytes.len() > SOURCE_BYTES_MAX {
        "bound dc_source_bytes_max".to_owned()
    } else {
        render(std::str::from_utf8(&bytes).map_err(|_| "input is not UTF-8")?)
    };
    io::stdout().write_all(result.as_bytes()).map_err(|error| format!("output write: {error}"))
}
