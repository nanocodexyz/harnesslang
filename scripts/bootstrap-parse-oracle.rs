#![allow(dead_code)]

#[path = "../src/effect.rs"]
mod effect;
#[path = "../src/syntax/mod.rs"]
mod syntax;

mod fragment {
    include!("../src/syntax/parser.rs");

    pub fn expression(tokens: &[Lexeme]) -> Parsed<Expr> {
        let mut parser = Parser::new(tokens);
        let value = parser.expr()?;
        if parser.peek().token != Token::End {
            return Err(parser.unexpected("end of file"));
        }
        Ok(value)
    }

    pub fn type_expression(tokens: &[Lexeme]) -> Parsed<TypeExpr> {
        let mut parser = Parser::new(tokens);
        let value = parser.type_expr()?;
        if parser.peek().token != Token::End {
            return Err(parser.unexpected("end of file"));
        }
        Ok(value)
    }
}

use std::fs;
use std::io::{self, Read, Write};
use syntax::ast::{Expr, TypeExpr};
use syntax::{Diagnostic, Position};

const SOURCE_BYTES_MAX: usize = 131072;
const SOURCE_READ_BYTES_MAX: usize = SOURCE_BYTES_MAX + 1;

fn hex(bytes: &[u8]) -> String {
    use std::fmt::Write;
    let mut result = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        write!(result, "{byte:02x}").expect("formatting a string succeeds");
    }
    result
}

const ABSENT: u32 = u32::MAX;
const TOKEN_HEADER_BYTES: u32 = 13;
const NUMBER_BYTES: u32 = 8;
const TYPE_NODE_BYTES: usize = 21;
const TYPE_HEADER_BYTES: usize = 8;

struct Tokens {
    entries: Vec<(Position, u32)>,
}

impl Tokens {
    fn new(tokens: &[syntax::lexer::Lexeme]) -> Self {
        use syntax::lexer::Token;
        let mut entries = Vec::with_capacity(tokens.len());
        let mut offset = 0u32;
        for token in tokens {
            entries.push((token.at, offset));
            let payload = match &token.token {
                Token::Name(value) | Token::Text(value) => u32::try_from(value.len()).unwrap(),
                Token::Number(_) => NUMBER_BYTES,
                Token::Symbol(value) => u32::try_from(value.text().len()).unwrap(),
                Token::End => 0,
            };
            offset += TOKEN_HEADER_BYTES + payload;
        }
        Self { entries }
    }

    fn at(&self, position: Position) -> u32 {
        self.entries
            .binary_search_by_key(&position, |(position, _)| *position)
            .map(|index| self.entries[index].1)
            .expect("every AST position references a source token")
    }
}

struct TypeArena<'a> {
    tokens: &'a Tokens,
    nodes: Vec<u8>,
    count: u32,
}

impl TypeArena<'_> {
    fn project(&mut self, value: &TypeExpr, depth: u32) -> u32 {
        assert!(depth < fragment::NESTING_DEPTH_MAX);
        let (kind, name, child) = match value {
            TypeExpr::Named(name) => (1, self.tokens.at(name.at), ABSENT),
            TypeExpr::List {
                element, capacity, ..
            } => {
                let child = self.project(element, depth + 1);
                (2, self.tokens.at(capacity.at), child)
            }
            TypeExpr::Known { inner, .. } => (3, ABSENT, self.project(inner, depth + 1)),
            TypeExpr::Maybe { inner, .. } => (4, ABSENT, self.project(inner, depth + 1)),
            TypeExpr::Blob { bytes, .. } => (5, self.tokens.at(bytes.at), ABSENT),
            TypeExpr::Bytes { capacity, .. } => (6, self.tokens.at(capacity.at), ABSENT),
        };
        let at = value.at();
        self.nodes.push(kind);
        for word in [at.line, at.column, self.tokens.at(at), name, child] {
            self.nodes.extend_from_slice(&word.to_le_bytes());
        }
        let id = self.count;
        self.count += 1;
        assert_eq!(self.nodes.len(), self.count as usize * TYPE_NODE_BYTES);
        id
    }

    fn render(value: &TypeExpr, tokens: &Tokens) -> String {
        let mut arena = TypeArena {
            tokens,
            nodes: Vec::new(),
            count: 0,
        };
        let root = arena.project(value, 0);
        let mut bytes = Vec::with_capacity(TYPE_HEADER_BYTES + arena.nodes.len());
        bytes.extend_from_slice(&arena.count.to_le_bytes());
        bytes.extend_from_slice(&root.to_le_bytes());
        bytes.extend_from_slice(&arena.nodes);
        format!("ok {}", hex(&bytes))
    }
}

fn type_error(error: &Diagnostic) -> u32 {
    let message = error.message.as_str();
    if message.starts_with("nesting is deeper") {
        10
    } else if message.starts_with("expected end of file,") {
        11
    } else if message.starts_with("expected a type, found keyword") {
        2
    } else if message.starts_with("expected a type,") {
        1
    } else if message.starts_with("expected '<',") {
        3
    } else if message == "a list needs a capacity: write list<T, constant>" {
        4
    } else if message.starts_with("expected ',',") {
        5
    } else if message.contains("must be a named constant, found number") {
        6
    } else if message.starts_with("expected a named constant for ")
        && message.contains(", found keyword")
    {
        7
    } else if message.starts_with("expected a named constant for ") {
        8
    } else if message.starts_with("expected '>',") {
        9
    } else {
        panic!("unmapped type parser diagnostic: {message}")
    }
}

struct ExpressionArena<'a> {
    tokens: &'a Tokens,
    nodes: Vec<[u32; 8]>,
    edges: Vec<[u32; 4]>,
}

impl Tokens {
    fn index(&self, position: Position) -> u32 {
        let index = self
            .entries
            .binary_search_by_key(&position, |(position, _)| *position)
            .expect("every AST position references a source token");
        u32::try_from(index).expect("source policy bounds token indexes")
    }
}

impl ExpressionArena<'_> {
    fn append(&mut self, node: [u32; 8]) -> u32 {
        assert!(self.nodes.len() < self.tokens.entries.len());
        let id = u32::try_from(self.nodes.len()).unwrap();
        self.nodes.push(node);
        id
    }

    fn call(&mut self, value: &Expr, depth: usize) -> u32 {
        let Expr::Call {
            callee,
            args,
            mode,
            settings,
        } = value
        else {
            unreachable!()
        };
        let owner = self.tokens.index(callee.at);
        for argument in args {
            let child = self.project(argument, depth + 1);
            self.edges.push([owner, 1, ABSENT, child]);
        }
        if let Some(settings) = settings {
            for (key, value) in &settings.fields {
                let child = self.project(value, depth + 1);
                self.edges
                    .push([owner, 2, self.tokens.index(key.at), child]);
            }
        }
        self.append([
            6,
            owner,
            mode.as_ref()
                .map_or(ABSENT, |name| self.tokens.index(name.at)),
            settings
                .as_ref()
                .map_or(ABSENT, |value| self.tokens.index(value.at)),
            u32::try_from(args.len()).unwrap(),
            settings
                .as_ref()
                .map_or(0, |value| u32::try_from(value.fields.len()).unwrap()),
            ABSENT,
            ABSENT,
        ])
    }

    fn project(&mut self, value: &Expr, depth: usize) -> u32 {
        assert!(depth < self.tokens.entries.len());
        let mut node = [ABSENT; 8];
        node[1] = self.tokens.index(value.at());
        match value {
            Expr::Number(_, _) => node[0] = 1,
            Expr::Text(_, _) => node[0] = 2,
            Expr::Bool(value, _) => {
                node[0] = 3;
                node[2] = u32::from(*value);
            }
            Expr::Name(_) => node[0] = 4,
            Expr::Member { base, field } => {
                node[0] = 5;
                node[1] = self.tokens.index(field.at);
                node[2] = self.project(base, depth + 1);
                node[3] = node[1];
            }
            Expr::Call { .. } => return self.call(value, depth),
            Expr::Binary {
                op, left, right, ..
            } => {
                node[0] = 7;
                node[2] = binary_code(*op);
                node[3] = self.project(left, depth + 1);
                node[4] = self.project(right, depth + 1);
            }
            Expr::Not { operand, .. } => {
                node[0] = 8;
                node[2] = self.project(operand, depth + 1);
            }
            Expr::Take { events, .. } => {
                node[0] = 9;
                node[2] = self.tokens.index(events.at);
            }
            Expr::With { list, entry, .. } => {
                node[0] = 10;
                node[2] = self.project(list, depth + 1);
                node[3] = self.project(entry, depth + 1);
            }
            Expr::Index { base, index, .. } => {
                node[0] = 11;
                node[2] = self.project(base, depth + 1);
                node[3] = self.project(index, depth + 1);
            }
            Expr::Empty(_) => node[0] = 12,
        }
        self.append(node)
    }

    fn render(value: &Expr, tokens: &Tokens) -> String {
        let mut arena = ExpressionArena {
            tokens,
            nodes: Vec::new(),
            edges: Vec::new(),
        };
        let root = arena.project(value, 0);
        assert!(arena.edges.len() < tokens.entries.len());
        let mut bytes = Vec::new();
        for word in [
            1,
            root,
            u32::try_from(arena.nodes.len()).unwrap(),
            u32::try_from(arena.edges.len()).unwrap(),
        ] {
            bytes.extend_from_slice(&word.to_le_bytes());
        }
        for node in arena.nodes {
            for word in node {
                bytes.extend_from_slice(&word.to_le_bytes());
            }
        }
        for edge in arena.edges {
            for word in edge {
                bytes.extend_from_slice(&word.to_le_bytes());
            }
        }
        format!("ok {}", hex(&bytes))
    }
}

fn binary_code(value: syntax::ast::BinaryOp) -> u32 {
    use syntax::ast::BinaryOp;
    match value {
        BinaryOp::Add => 1,
        BinaryOp::Subtract => 2,
        BinaryOp::Multiply => 3,
        BinaryOp::Divide => 4,
        BinaryOp::Remainder => 5,
        BinaryOp::Concat => 6,
        BinaryOp::Equal => 7,
        BinaryOp::NotEqual => 8,
        BinaryOp::Less => 9,
        BinaryOp::LessEqual => 10,
        BinaryOp::Greater => 11,
        BinaryOp::GreaterEqual => 12,
        BinaryOp::And => 13,
        BinaryOp::Or => 14,
    }
}

fn expression_error(error: &Diagnostic) -> u32 {
    let message = error.message.as_str();
    if message.starts_with("nesting is deeper") {
        9
    } else if message.starts_with("expected end of file,") {
        8
    } else if message.starts_with("expected ')',") {
        3
    } else if message.starts_with("expected ']',") {
        4
    } else if message.starts_with("expected ':',") {
        5
    } else if message.starts_with("expected '}',") {
        6
    } else if message.starts_with("expected 'most',") {
        7
    } else if message.starts_with("expected an expression, found keyword") {
        2
    } else if message.starts_with("expected an expression,") {
        1
    } else if message.starts_with("expected a field name,")
        || message.starts_with("expected the events to take,")
        || message.starts_with("expected a model call mode,")
        || message.starts_with("expected a model setting,")
        || message.starts_with("expected a named constant for the most a wait sleeps,")
        || message.starts_with("the most a wait sleeps must be a named constant,")
    {
        2
    } else {
        panic!("unmapped expression parser diagnostic: {message}")
    }
}

fn render(component: &str, source: &str) -> String {
    let tokens = match syntax::lexer::lex(source) {
        Ok(tokens) => tokens,
        Err(error) => {
            return format!(
                "invalid source {} {} {}",
                error.at.line,
                error.at.column,
                hex(error.message.as_bytes())
            );
        }
    };
    let offsets = Tokens::new(&tokens);
    let result = match component {
        "expr" => {
            fragment::expression(&tokens).map(|value| ExpressionArena::render(&value, &offsets))
        }
        "type" => {
            fragment::type_expression(&tokens).map(|value| TypeArena::render(&value, &offsets))
        }
        _ => unreachable!(),
    };
    match result {
        Ok(value) => value,
        Err(error) => format!(
            "error {} {} {}",
            error.at.line,
            error.at.column,
            if component == "expr" {
                expression_error(&error)
            } else {
                type_error(&error)
            }
        ),
    }
}

fn main() -> Result<(), String> {
    let arguments: Vec<_> = std::env::args().collect();
    let [_, component, path] = arguments.as_slice() else {
        return Err("usage: bootstrap-parse-oracle expr|type SOURCE".to_owned());
    };
    if component != "expr" && component != "type" {
        return Err("expected expr or type".to_owned());
    }
    let file = fs::File::open(path).map_err(|error| format!("input open: {error}"))?;
    let mut bytes = Vec::with_capacity(SOURCE_READ_BYTES_MAX);
    file.take(SOURCE_READ_BYTES_MAX as u64)
        .read_to_end(&mut bytes)
        .map_err(|error| format!("input read: {error}"))?;
    let result = if bytes.len() > SOURCE_BYTES_MAX {
        "bound source_bytes_max".to_owned()
    } else {
        render(
            component,
            std::str::from_utf8(&bytes).map_err(|_| "input is not UTF-8")?,
        )
    };
    io::stdout()
        .write_all(result.as_bytes())
        .map_err(|error| format!("output write: {error}"))
}
