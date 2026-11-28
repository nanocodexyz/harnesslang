#[path = "../src/effect.rs"]
mod effect;
#[path = "../src/syntax/mod.rs"]
mod syntax;

use std::{
    env, fs,
    io::{self, Write},
};
use syntax::lexer::{Lexeme, Symbol, Token};
use syntax::{Diagnostic, Position};

const SOURCE_BYTES_MAX: usize = 131072;
const HEADER_BYTES: usize = 13;
const NUMBER_BYTES: usize = 8;
const TOKEN_BYTES_MAX: usize = SOURCE_BYTES_MAX * (HEADER_BYTES + NUMBER_BYTES) + HEADER_BYTES;
const RESULT_BYTES_MAX: usize = 3 + TOKEN_BYTES_MAX * 2;

fn symbol(bytes: &[u8]) -> Result<Symbol, String> {
    let symbols = [
        Symbol::LeftBrace,
        Symbol::RightBrace,
        Symbol::LeftParen,
        Symbol::RightParen,
        Symbol::Less,
        Symbol::LessEqual,
        Symbol::Greater,
        Symbol::GreaterEqual,
        Symbol::Comma,
        Symbol::Colon,
        Symbol::Assign,
        Symbol::Equal,
        Symbol::NotEqual,
        Symbol::Arrow,
        Symbol::FatArrow,
        Symbol::Plus,
        Symbol::PlusPlus,
        Symbol::Minus,
        Symbol::Star,
        Symbol::Slash,
        Symbol::Percent,
        Symbol::LeftBracket,
        Symbol::RightBracket,
        Symbol::Dot,
        Symbol::Bar,
    ];
    symbols
        .into_iter()
        .find(|value| value.text().as_bytes() == bytes)
        .ok_or_else(|| "invalid canonical symbol".to_owned())
}

fn unhex(input: &[u8]) -> Result<Vec<u8>, String> {
    let hex = input
        .strip_prefix(b"ok ")
        .ok_or("expected successful lexer result")?;
    if hex.len() % 2 != 0 {
        return Err("odd canonical hex length".to_owned());
    }
    let mut bytes = Vec::with_capacity(hex.len() / 2);
    for pair in hex.chunks_exact(2) {
        let high = char::from(pair[0])
            .to_digit(16)
            .ok_or("invalid canonical hex")?;
        let low = char::from(pair[1])
            .to_digit(16)
            .ok_or("invalid canonical hex")?;
        bytes.push((high * 16 + low) as u8);
    }
    Ok(bytes)
}

fn word(bytes: &[u8]) -> u32 {
    u32::from_le_bytes(bytes.try_into().expect("a header word has four bytes"))
}

fn token(kind: u8, payload: &[u8]) -> Result<Token, String> {
    let text = || String::from_utf8(payload.to_vec()).map_err(|_| "invalid token UTF-8".to_owned());
    match kind {
        1 => Ok(Token::Name(text()?)),
        2 if payload.len() == NUMBER_BYTES => Ok(Token::Number(u64::from_le_bytes(
            payload.try_into().expect("a number has eight bytes"),
        ))),
        3 => Ok(Token::Text(text()?)),
        4 => Ok(Token::Symbol(symbol(payload)?)),
        5 if payload.is_empty() => Ok(Token::End),
        _ => Err("invalid canonical token kind or payload".to_owned()),
    }
}

fn lexemes(bytes: &[u8]) -> Result<Vec<Lexeme>, String> {
    let mut out = Vec::new();
    let mut at = 0;
    let mut ended = false;
    for _ in 0..=SOURCE_BYTES_MAX {
        if at == bytes.len() {
            break;
        }
        if ended {
            return Err("tokens after end of file".to_owned());
        }
        let header = bytes
            .get(at..at + HEADER_BYTES)
            .ok_or("short canonical header")?;
        let position = Position {
            line: word(&header[1..5]),
            column: word(&header[5..9]),
        };
        if position.line == 0
            || position.column == 0
            || position.line as usize > SOURCE_BYTES_MAX + 1
            || position.column as usize > SOURCE_BYTES_MAX + 1
        {
            return Err("canonical position outside source policy".to_owned());
        }
        let size = word(&header[9..13]) as usize;
        at += HEADER_BYTES;
        let end = at
            .checked_add(size)
            .ok_or("canonical payload size overflow")?;
        let payload = bytes.get(at..end).ok_or("short canonical payload")?;
        let value = token(header[0], payload)?;
        ended = matches!(value, Token::End);
        out.push(Lexeme {
            token: value,
            at: position,
        });
        at = end;
    }
    if at != bytes.len() {
        return Err("bound tokens_max".to_owned());
    }
    if !ended {
        return Err("missing end of file".to_owned());
    }
    Ok(out)
}

fn render(result: Result<syntax::ast::Program, Diagnostic>) -> String {
    match result {
        Ok(program) => format!("ok {program:?}"),
        Err(error) => format!(
            "error {} {} {}",
            error.at.line, error.at.column, error.message
        ),
    }
}

fn main() -> Result<(), String> {
    let args: Vec<_> = env::args().collect();
    let [_, mode, path] = args.as_slice() else {
        return Err("usage: bootstrap-front-parse source|tokens PATH".to_owned());
    };
    let limit = match mode.as_str() {
        "source" => SOURCE_BYTES_MAX,
        "tokens" => RESULT_BYTES_MAX,
        _ => return Err("expected source or tokens mode".to_owned()),
    };
    if fs::metadata(path).map_err(|error| error.to_string())?.len() > limit as u64 {
        return Err("bound input_bytes_max".to_owned());
    }
    let input = fs::read(path).map_err(|error| error.to_string())?;
    if input.len() > limit {
        return Err("bound input_bytes_max".to_owned());
    }
    let result = if mode == "source" {
        let source = std::str::from_utf8(&input).map_err(|_| "source is not UTF-8")?;
        render(syntax::parse(source))
    } else {
        let bytes = unhex(&input)?;
        let tokens = lexemes(&bytes)?;
        render(syntax::parser::Parser::new(&tokens).program())
    };
    io::stdout()
        .write_all(result.as_bytes())
        .map_err(|error| error.to_string())
}
