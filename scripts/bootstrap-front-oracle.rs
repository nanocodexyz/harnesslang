use std::fs;
use std::io::{self, Read, Write};

#[allow(dead_code)]
#[path = "../src/syntax/lexer.rs"]
mod lexer;

mod syntax {
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct Position {
        pub line: u32,
        pub column: u32,
    }

    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct Diagnostic {
        pub at: Position,
        pub message: String,
    }

    impl Diagnostic {
        pub fn new(at: Position, message: impl Into<String>) -> Self {
            Self {
                at,
                message: message.into(),
            }
        }
    }
}

const SOURCE_BYTES_MAX: usize = 131072;
const SOURCE_READ_BYTES_MAX: usize = SOURCE_BYTES_MAX + 1;
const HEADER_BYTES: usize = 13;
const NUMBER_BYTES: usize = 8;
const TOKEN_BYTES_PER_SOURCE_BYTE: usize = HEADER_BYTES + NUMBER_BYTES;
const HEX_BYTES_PER_BYTE: usize = 2;
const TOKEN_NAME: u8 = 1;
const TOKEN_NUMBER: u8 = 2;
const TOKEN_TEXT: u8 = 3;
const TOKEN_SYMBOL: u8 = 4;
const TOKEN_END: u8 = 5;

fn category(message: &str) -> u8 {
    match message {
        "number does not fit in u64" => 1,
        "a hex number needs a digit after 0x" => 2,
        "a number is followed by a letter" => 3,
        message if message.starts_with("unknown escape in byte literal:") => 4,
        "a byte literal holds one ascii character, such as 'a'" => 5,
        "byte literal is not closed with '" => 6,
        "text literal is not closed before the end of the file" => 7,
        "text literal is not closed before the end of its line" => 8,
        message if message.starts_with("unknown escape in text literal:") => 9,
        message if message.starts_with("unexpected character ") => 10,
        _ => panic!("unmapped lexer diagnostic: {message}"),
    }
}

fn record(out: &mut Vec<u8>, kind: u8, at: syntax::Position, payload: &[u8]) {
    assert!(payload.len() <= SOURCE_BYTES_MAX);
    out.push(kind);
    out.extend_from_slice(&at.line.to_le_bytes());
    out.extend_from_slice(&at.column.to_le_bytes());
    out.extend_from_slice(
        &u32::try_from(payload.len())
            .expect("source policy bounds payload length")
            .to_le_bytes(),
    );
    out.extend_from_slice(payload);
}

fn canonical(tokens: &[lexer::Lexeme], source_bytes: usize) -> String {
    assert!(source_bytes <= SOURCE_BYTES_MAX);
    assert!(!tokens.is_empty());
    assert!(tokens.len() <= source_bytes + 1);
    assert_eq!(tokens.last().unwrap().token, lexer::Token::End);
    let token_bytes_max = source_bytes * TOKEN_BYTES_PER_SOURCE_BYTE + HEADER_BYTES;
    let mut out = Vec::with_capacity(token_bytes_max);
    for token in tokens {
        assert!(token.at.line > 0);
        assert!(token.at.column > 0);
        match &token.token {
            lexer::Token::Name(value) => record(&mut out, TOKEN_NAME, token.at, value.as_bytes()),
            lexer::Token::Number(value) => {
                record(&mut out, TOKEN_NUMBER, token.at, &value.to_le_bytes());
            }
            lexer::Token::Text(value) => record(&mut out, TOKEN_TEXT, token.at, value.as_bytes()),
            lexer::Token::Symbol(value) => {
                record(&mut out, TOKEN_SYMBOL, token.at, value.text().as_bytes());
            }
            lexer::Token::End => record(&mut out, TOKEN_END, token.at, &[]),
        }
    }
    assert!(out.len() <= token_bytes_max);
    let mut result = String::with_capacity("ok ".len() + out.len() * HEX_BYTES_PER_BYTE);
    result.push_str("ok ");
    for byte in out {
        use std::fmt::Write;
        write!(result, "{byte:02x}").expect("formatting into a string succeeds");
    }
    result
}

fn main() -> Result<(), String> {
    let arguments: Vec<String> = std::env::args().collect();
    let [_, path] = arguments.as_slice() else {
        return Err("usage: bootstrap-front-oracle <source.hl>".to_owned());
    };
    let file = fs::File::open(path).map_err(|error| format!("input open: {error}"))?;
    let mut bytes = Vec::with_capacity(SOURCE_READ_BYTES_MAX);
    file.take(SOURCE_READ_BYTES_MAX as u64)
        .read_to_end(&mut bytes)
        .map_err(|error| format!("input read: {error}"))?;
    assert!(bytes.len() <= SOURCE_READ_BYTES_MAX);
    let result = if bytes.len() > SOURCE_BYTES_MAX {
        "bound source_bytes_max".to_owned()
    } else {
        let source = String::from_utf8(bytes).map_err(|error| format!("input utf8: {error}"))?;
        match lexer::lex(&source) {
            Ok(tokens) => canonical(&tokens, source.len()),
            Err(error) => format!(
                "error {} {} {}",
                error.at.line,
                error.at.column,
                category(&error.message)
            ),
        }
    };
    io::stdout()
        .write_all(result.as_bytes())
        .map_err(|error| format!("output write: {error}"))
}
