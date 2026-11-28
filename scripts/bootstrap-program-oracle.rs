#![allow(dead_code)]

#[path = "../src/effect.rs"]
mod effect;
#[path = "../src/syntax/mod.rs"]
mod syntax;

use std::fs;
use std::io::{self, Read, Write};
use syntax::ast::*;
use syntax::{Diagnostic, Position};

const SOURCE_BYTES_MAX: usize = 131072;
const SOURCE_READ_BYTES_MAX: usize = SOURCE_BYTES_MAX + 1;
const OUTPUT_BYTES_MAX: usize = 134218752;
const PROJECTION_EVENTS_PER_TOKEN_MAX: usize = 1024;
const TOKEN_HEADER_BYTES_POLICY: usize = 13;
const TOKEN_BYTES_PER_SOURCE_BYTE: usize = TOKEN_HEADER_BYTES_POLICY + 8;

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
        assert!(depth < syntax::parser::NESTING_DEPTH_MAX);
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

    fn render(value: &TypeExpr, tokens: &Tokens) -> Vec<u8> {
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
        bytes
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

    fn render(value: &Expr, tokens: &Tokens) -> Vec<u8> {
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
        bytes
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

#[derive(Clone, Copy)]
enum Task<'a> {
    Program(&'a Program),
    Item(&'a Item),
    Block(&'a Block),
    Stmt(&'a Stmt),
    Name(&'a Name),
    Expr(&'a Expr),
    TypeExpr(&'a TypeExpr),
    Param(&'a Param),
    CodeField(&'a CodeField),
    VariantDef(&'a VariantDef),
    TypeBody(&'a TypeBody),
    Idle(&'a Idle),
    Climb(&'a Climb),
    ClimbCost(&'a ClimbCost),
    Metric(&'a Metric),
    Rule(&'a Rule),
    ClimbBlock(&'a ClimbBlock),
    Yield(&'a Yield),
    Arm(&'a Arm),
    RewriteArm(&'a RewriteArm),
    Pattern(&'a Pattern),
    Items(&'a [Item]),
    Stmts(&'a [Stmt]),
    Names(&'a [Name]),
    Exprs(&'a [Expr]),
    Params(&'a [Param]),
    CodeFields(&'a [CodeField]),
    VariantDefs(&'a [VariantDef]),
    TypeExprs(&'a [TypeExpr]),
    Metrics(&'a [Metric]),
    Arms(&'a [Arm]),
    RewriteArms(&'a [RewriteArm]),
    OptionalName(&'a Option<Name>),
    OptionalExpr(&'a Option<Expr>),
    OptionalTypeExpr(&'a Option<TypeExpr>),
    OptionalBlock(&'a Option<Block>),
    OptionalIdle(&'a Option<Idle>),
    OptionalClimbCost(&'a Option<ClimbCost>),
    Defaults(&'a [Option<Expr>]),
    Position(Position),
    OptionalPosition(Option<Position>),
    Scalar(u64),
    Event(u32, u32, u32),
}

struct Projection<'a> {
    tokens: Tokens,
    lexemes: &'a [syntax::lexer::Lexeme],
    pending: Vec<Task<'a>>,
    output: Vec<u8>,
}

impl<'a> Projection<'a> {
    fn event(&mut self, tag: u32, a: u32, b: u32) {
        assert!(self.output.len() + 12 <= OUTPUT_BYTES_MAX);
        for word in [tag, a, b] {
            self.output.extend_from_slice(&word.to_le_bytes());
        }
    }

    fn fields(&mut self, kind: u32, at: u32, fields: &[Task<'a>]) {
        self.pending.push(Task::Event(2, kind, 0));
        self.pending.extend(fields.iter().rev().copied());
        self.pending.push(Task::Event(1, kind, at));
    }

    fn vector<T>(&mut self, values: &'a [T], project: fn(&'a T) -> Task<'a>) {
        assert!(values.len() <= self.lexemes.len());
        self.pending.push(Task::Event(6, 0, 0));
        self.pending.extend(values.iter().rev().map(project));
        self.pending.push(Task::Event(5, 0, 0));
    }

    fn optional<T>(&mut self, value: &'a Option<T>, project: fn(&'a T) -> Task<'a>) {
        self.event(4, u32::from(value.is_some()), 0);
        if let Some(value) = value {
            self.pending.push(project(value));
        }
    }

    fn name(&mut self, name: &Name) {
        let index = self.tokens.index(name.at);
        let source = match &self.lexemes[index as usize].token {
            syntax::lexer::Token::Name(text) | syntax::lexer::Token::Text(text) => text,
            _ => panic!("AST names reference name or text tokens"),
        };
        let synthetic = source != &name.text;
        if synthetic {
            assert_eq!(name.text, syntax::parser::SESSION_END_HANDLER);
            assert_eq!(source, "session");
        }
        self.event(3, index, u32::from(synthetic));
    }

    fn arena(&mut self, tag: u32, bytes: Vec<u8>) {
        assert!(self.output.len() + 12 + bytes.len() <= OUTPUT_BYTES_MAX);
        self.event(tag, u32::try_from(bytes.len()).unwrap(), 0);
        self.output.extend_from_slice(&bytes);
    }

    fn render(program: &'a Program, lexemes: &'a [syntax::lexer::Lexeme]) -> Vec<u8> {
        let mut state = Self {
            tokens: Tokens::new(lexemes),
            lexemes,
            pending: vec![Task::Program(program)],
            output: Vec::new(),
        };
        let visits_max = lexemes.len() * PROJECTION_EVENTS_PER_TOKEN_MAX;
        for _ in 0..visits_max {
            let Some(task) = state.pending.pop() else {
                return state.output;
            };
            state.step(task);
            assert!(state.pending.len() <= visits_max);
        }
        panic!("AST projection exceeds token-derived visit bound");
    }

    fn step(&mut self, task: Task<'a>) {
        match task {
            Task::Event(tag, a, b) => self.event(tag, a, b),
            Task::Name(value) => self.name(value),
            Task::Position(value) => self.event(7, self.tokens.index(value), 0),
            Task::Scalar(value) => self.event(7, u32::try_from(value).unwrap(), 0),
            Task::Expr(value) => self.arena(8, ExpressionArena::render(value, &self.tokens)),
            Task::TypeExpr(value) => self.arena(9, TypeArena::render(value, &self.tokens)),
            Task::OptionalPosition(value) => {
                self.event(4, u32::from(value.is_some()), 0);
                if let Some(value) = value {
                    self.pending.push(Task::Position(value));
                }
            }
            Task::Items(values) => self.vector(values, Task::Item),
            Task::Stmts(values) => self.vector(values, Task::Stmt),
            Task::Names(values) => self.vector(values, Task::Name),
            Task::Exprs(values) => self.vector(values, Task::Expr),
            Task::Params(values) => self.vector(values, Task::Param),
            Task::CodeFields(values) => self.vector(values, Task::CodeField),
            Task::VariantDefs(values) => self.vector(values, Task::VariantDef),
            Task::TypeExprs(values) => self.vector(values, Task::TypeExpr),
            Task::Metrics(values) => self.vector(values, Task::Metric),
            Task::Arms(values) => self.vector(values, Task::Arm),
            Task::RewriteArms(values) => self.vector(values, Task::RewriteArm),
            Task::OptionalName(value) => self.optional(value, Task::Name),
            Task::OptionalExpr(value) => self.optional(value, Task::Expr),
            Task::OptionalTypeExpr(value) => self.optional(value, Task::TypeExpr),
            Task::OptionalBlock(value) => self.optional(value, Task::Block),
            Task::OptionalIdle(value) => self.optional(value, Task::Idle),
            Task::OptionalClimbCost(value) => self.optional(value, Task::ClimbCost),
            Task::Defaults(values) => self.vector(values, Task::OptionalExpr),
            Task::Item(value) => self.item(value),
            Task::Stmt(value) => self.statement(value),
            Task::Climb(value) => self.climb(value),
            Task::Program(value) => self.fields(
                1,
                ABSENT,
                &[Task::Name(&value.name), Task::Items(&value.items)],
            ),
            Task::Block(value) => self.fields(
                10,
                self.tokens.index(value.at),
                &[Task::Stmts(&value.statements)],
            ),
            Task::Param(value) => self.fields(
                29,
                ABSENT,
                &[Task::Name(&value.name), Task::TypeExpr(&value.ty)],
            ),
            Task::CodeField(value) => self.fields(
                30,
                ABSENT,
                &[Task::Name(&value.key), Task::Name(&value.value)],
            ),
            value => self.step_1(value),
        }
    }

    fn step_1(&mut self, task: Task<'a>) {
        match task {
            Task::VariantDef(value) => self.fields(
                28,
                ABSENT,
                &[Task::Name(&value.name), Task::TypeExprs(&value.fields)],
            ),
            Task::Idle(value) => self.fields(
                31,
                ABSENT,
                &[Task::Name(&value.due), Task::Name(&value.bound)],
            ),
            Task::ClimbCost(value) => self.fields(
                123,
                ABSENT,
                &[
                    Task::Name(&value.budget),
                    Task::Name(&value.propose),
                    Task::Name(&value.trial),
                ],
            ),
            Task::Metric(value) => self.fields(
                124,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::Scalar(u64::from(value.higher)),
                    Task::Name(&value.max),
                    Task::OptionalName(&value.within),
                ],
            ),
            Task::ClimbBlock(value) => self.fields(
                129,
                ABSENT,
                &[Task::Name(&value.param), Task::Block(&value.body)],
            ),
            Task::Arm(value) => self.fields(
                119,
                ABSENT,
                &[Task::Pattern(&value.pattern), Task::Block(&value.body)],
            ),
            Task::RewriteArm(value) => self.fields(
                120,
                ABSENT,
                &[
                    Task::Pattern(&value.pattern),
                    Task::OptionalExpr(&value.entry),
                ],
            ),
            Task::TypeBody(value) => match value {
                TypeBody::Variants(values) => self.fields(26, ABSENT, &[Task::VariantDefs(values)]),
                TypeBody::Values(values) => self.fields(27, ABSENT, &[Task::Names(values)]),
            },
            value => self.step_2(value),
        }
    }

    fn step_2(&mut self, task: Task<'a>) {
        match task {
            Task::Pattern(value) => match value {
                Pattern::Variant { name, bindings } => {
                    self.fields(121, ABSENT, &[Task::Name(name), Task::Names(bindings)])
                }
                Pattern::Value(name) => self.fields(122, ABSENT, &[Task::Name(name)]),
            },
            Task::Rule(value) => match value {
                Rule::Mean(name) => self.fields(125, ABSENT, &[Task::Name(name)]),
                Rule::Sign(name) => self.fields(126, ABSENT, &[Task::Name(name)]),
                Rule::Best(name) => self.fields(127, ABSENT, &[Task::Name(name)]),
                Rule::When { names, condition } => {
                    self.fields(128, ABSENT, &[Task::Names(names), Task::Expr(condition)])
                }
            },
            Task::Yield(value) => match value {
                Yield::Candidate { value, hypothesis } => {
                    self.fields(130, ABSENT, &[Task::Expr(value), Task::Expr(hypothesis)])
                }
                Yield::Score(values) => self.fields(131, ABSENT, &[Task::Exprs(values)]),
                Yield::Cost(value) => self.fields(132, ABSENT, &[Task::Expr(value)]),
            },
            _ => unreachable!("earlier projection stage consumed this variant"),
        }
    }

    fn item(&mut self, item: &'a Item) {
        match item {
            Item::Const(value) => self.fields(
                11,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::TypeExpr(&value.ty),
                    Task::Scalar(value.value & u64::from(u32::MAX)),
                    Task::Scalar(value.value >> 32),
                ],
            ),
            Item::Type(value) => self.fields(
                12,
                ABSENT,
                &[Task::Name(&value.name), Task::TypeBody(&value.body)],
            ),
            Item::Tool(value) => self.fields(
                13,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::Params(&value.params),
                    Task::Defaults(&value.defaults),
                    Task::TypeExpr(&value.returns),
                    Task::OptionalTypeExpr(&value.attaches),
                    Task::Scalar(effect_code(value.effect)),
                    Task::OptionalPosition(value.recoverable),
                    Task::Names(&value.interrupts),
                    Task::OptionalName(&value.jobs),
                    Task::OptionalName(&value.finds),
                    Task::OptionalName(&value.paid),
                ],
            ),
            Item::Code(value) => self.fields(
                14,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::Names(&value.tools),
                    Task::CodeFields(&value.fields),
                    Task::Names(&value.interrupts),
                ],
            ),
            Item::Wallet(value) => self.fields(
                15,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::Name(&value.spend),
                    Task::Name(&value.charge),
                    Task::Name(&value.payments),
                ],
            ),
            value => self.item_1(value),
        }
    }

    fn item_1(&mut self, item: &'a Item) {
        match item {
            Item::Listing(value) => self.fields(
                16,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::Name(&value.bound),
                    Task::Params(&value.params),
                    Task::Defaults(&value.defaults),
                    Task::Scalar(effect_code(value.effect)),
                    Task::OptionalName(&value.paid),
                ],
            ),
            Item::Model(value) => self.fields(
                17,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::Name(&value.calls),
                    Task::OptionalName(&value.reply),
                    Task::Names(&value.modes),
                    Task::Params(&value.settings),
                    Task::Defaults(&value.setting_defaults),
                    Task::OptionalName(&value.window),
                    Task::Names(&value.interrupts),
                    Task::OptionalName(&value.wire),
                ],
            ),
            Item::State(value) => self.fields(
                18,
                self.tokens.index(value.at),
                &[Task::Params(&value.fields)],
            ),
            Item::Invariant(value) => self.fields(
                19,
                ABSENT,
                &[Task::Name(&value.name), Task::Expr(&value.condition)],
            ),
            Item::Function(value) => self.fields(
                20,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::Params(&value.params),
                    Task::OptionalTypeExpr(&value.returns),
                    Task::Block(&value.body),
                ],
            ),
            value => self.item_2(value),
        }
    }

    fn item_2(&mut self, item: &'a Item) {
        match item {
            Item::Handler(value) => self.fields(
                21,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::Params(&value.params),
                    Task::TypeExpr(&value.returns),
                    Task::OptionalExpr(&value.requires),
                    Task::Block(&value.body),
                    Task::Scalar(u64::from(value.ends_session)),
                    Task::Scalar(u64::from(value.side)),
                    Task::OptionalIdle(&value.idle),
                ],
            ),
            Item::Event(value) => self.fields(
                22,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::Params(&value.params),
                    Task::OptionalName(&value.bound),
                ],
            ),
            Item::Hook(value) => self.fields(
                23,
                self.tokens.index(value.at),
                &[
                    Task::Scalar(hook_code(value.kind)),
                    Task::Params(&value.params),
                    Task::Block(&value.body),
                ],
            ),
            Item::Spawn(value) => self.fields(
                24,
                ABSENT,
                &[
                    Task::Name(&value.name),
                    Task::Name(&value.handler),
                    Task::Name(&value.file),
                    Task::OptionalName(&value.sessions),
                ],
            ),
            Item::Fork(value) => self.fields(
                25,
                ABSENT,
                &[Task::Name(&value.name), Task::Name(&value.at)],
            ),
            _ => unreachable!("earlier projection stage consumed this variant"),
        }
    }

    fn statement(&mut self, statement: &'a Stmt) {
        match statement {
            Stmt::Let { name, ty, value } => self.fields(
                101,
                ABSENT,
                &[
                    Task::Name(name),
                    Task::OptionalTypeExpr(ty),
                    Task::Expr(value),
                ],
            ),
            Stmt::Assign { name, value } => {
                self.fields(102, ABSENT, &[Task::Name(name), Task::Expr(value)])
            }
            Stmt::Var { name, ty, value } => self.fields(
                103,
                ABSENT,
                &[
                    Task::Name(name),
                    Task::OptionalTypeExpr(ty),
                    Task::Expr(value),
                ],
            ),
            Stmt::SetIndex {
                at,
                list,
                index,
                value,
            } => self.fields(
                104,
                self.tokens.index(*at),
                &[Task::Name(list), Task::Expr(index), Task::Expr(value)],
            ),
            Stmt::Push { at, list, value } => self.fields(
                105,
                self.tokens.index(*at),
                &[Task::Name(list), Task::Expr(value)],
            ),
            Stmt::Clear { at, list } => {
                self.fields(106, self.tokens.index(*at), &[Task::Name(list)])
            }
            Stmt::Keep {
                at,
                list,
                count,
                first,
            } => self.fields(
                107,
                self.tokens.index(*at),
                &[
                    Task::Name(list),
                    Task::Expr(count),
                    Task::OptionalExpr(first),
                ],
            ),
            value => self.statement_1(value),
        }
    }

    fn statement_1(&mut self, statement: &'a Stmt) {
        match statement {
            Stmt::Rewrite { at, list, arms } => self.fields(
                108,
                self.tokens.index(*at),
                &[Task::Name(list), Task::RewriteArms(arms)],
            ),
            Stmt::KeepBlobs { at, list, count } => self.fields(
                109,
                self.tokens.index(*at),
                &[Task::Name(list), Task::Name(count)],
            ),
            Stmt::If {
                at,
                condition,
                then,
                otherwise,
            } => self.fields(
                110,
                self.tokens.index(*at),
                &[
                    Task::Expr(condition),
                    Task::Block(then),
                    Task::OptionalBlock(otherwise),
                ],
            ),
            Stmt::Match { at, subject, arms } => self.fields(
                111,
                self.tokens.index(*at),
                &[Task::Expr(subject), Task::Arms(arms)],
            ),
            Stmt::Loop {
                at,
                name,
                bound,
                guard,
                body,
            } => self.fields(
                112,
                self.tokens.index(*at),
                &[
                    Task::Name(name),
                    Task::Name(bound),
                    Task::OptionalExpr(guard),
                    Task::Block(body),
                ],
            ),
            value => self.statement_2(value),
        }
    }

    fn statement_2(&mut self, statement: &'a Stmt) {
        match statement {
            Stmt::For {
                at,
                name,
                list,
                parallel,
                body,
            } => self.fields(
                113,
                self.tokens.index(*at),
                &[
                    Task::Name(name),
                    Task::Expr(list),
                    Task::Scalar(u64::from(*parallel)),
                    Task::Block(body),
                ],
            ),
            Stmt::Return { at, value } => {
                self.fields(114, self.tokens.index(*at), &[Task::Expr(value)])
            }
            Stmt::Call { callee, args } => {
                self.fields(115, ABSENT, &[Task::Name(callee), Task::Exprs(args)])
            }
            Stmt::Yield { at, kind } => {
                self.fields(118, self.tokens.index(*at), &[Task::Yield(kind)])
            }
            Stmt::Climb(value) => self.pending.push(Task::Climb(value)),
            Stmt::Inlined { .. } => panic!("production parser never constructs inlined statements"),
            _ => unreachable!("earlier projection stage consumed this variant"),
        }
    }

    fn climb(&mut self, value: &'a Climb) {
        self.fields(
            117,
            self.tokens.index(value.at),
            &[
                Task::Name(&value.name),
                Task::Name(&value.over),
                Task::OptionalExpr(&value.from),
                Task::Name(&value.ledger),
                Task::OptionalName(&value.end),
                Task::Name(&value.cycles),
                Task::OptionalName(&value.candidates),
                Task::Name(&value.trials),
                Task::OptionalClimbCost(&value.cost),
                Task::OptionalName(&value.wall),
                Task::OptionalName(&value.failures),
                Task::Metrics(&value.metrics),
                Task::Exprs(&value.gates),
                Task::Rule(&value.rule),
                Task::ClimbBlock(&value.propose),
                Task::ClimbBlock(&value.measure),
            ],
        );
    }
}

fn effect_code(value: effect::EffectClass) -> u64 {
    match value {
        effect::EffectClass::None => 0,
        effect::EffectClass::Idempotent => 1,
        effect::EffectClass::External => 2,
    }
}

fn hook_code(value: HookKind) -> u64 {
    HookKind::ALL
        .iter()
        .position(|kind| *kind == value)
        .unwrap() as u64
}

fn diagnostic(kind: &str, error: &Diagnostic) -> String {
    format!(
        "{kind} {} {} {}",
        error.at.line,
        error.at.column,
        hex(error.message.as_bytes())
    )
}

fn render(source: &str) -> String {
    let tokens = match syntax::lexer::lex(source) {
        Ok(tokens) => tokens,
        Err(error) => return diagnostic("lex_error", &error),
    };
    match syntax::parse(source) {
        Ok(program) => format!("ok {}", hex(&Projection::render(&program, &tokens))),
        Err(error) => diagnostic("error", &error),
    }
}

fn token_stream(source: &str) -> String {
    use syntax::lexer::Token;
    let tokens = match syntax::lexer::lex(source) {
        Ok(tokens) => tokens,
        Err(error) => return diagnostic("lex_error", &error),
    };
    let mut bytes = Vec::new();
    for value in tokens {
        let (kind, payload) = match value.token {
            Token::Name(value) => (1u8, value.into_bytes()),
            Token::Number(value) => (2, value.to_le_bytes().to_vec()),
            Token::Text(value) => (3, value.into_bytes()),
            Token::Symbol(value) => (4, value.text().as_bytes().to_vec()),
            Token::End => (5, Vec::new()),
        };
        bytes.push(kind);
        for word in [
            value.at.line,
            value.at.column,
            u32::try_from(payload.len()).unwrap(),
        ] {
            bytes.extend_from_slice(&word.to_le_bytes());
        }
        bytes.extend_from_slice(&payload);
    }
    assert!(
        bytes.len() <= SOURCE_BYTES_MAX * TOKEN_BYTES_PER_SOURCE_BYTE + TOKEN_HEADER_BYTES_POLICY
    );
    format!("ok {}", hex(&bytes))
}

fn main() -> Result<(), String> {
    let arguments: Vec<_> = std::env::args().collect();
    let (path, tokens_only) = match arguments.as_slice() {
        [_, path] => (path, false),
        [_, mode, path] if mode == "tokens" => (path, true),
        _ => return Err("usage: bootstrap-program-oracle [tokens] SOURCE".to_owned()),
    };
    let file = fs::File::open(path).map_err(|error| format!("input open: {error}"))?;
    let mut bytes = Vec::with_capacity(SOURCE_READ_BYTES_MAX);
    file.take(SOURCE_READ_BYTES_MAX as u64)
        .read_to_end(&mut bytes)
        .map_err(|error| format!("input read: {error}"))?;
    let result = if bytes.len() > SOURCE_BYTES_MAX {
        "bound source_bytes_max".to_owned()
    } else {
        let source = std::str::from_utf8(&bytes).map_err(|_| "input is not UTF-8")?;
        if tokens_only {
            token_stream(source)
        } else {
            render(source)
        }
    };
    io::stdout()
        .write_all(result.as_bytes())
        .map_err(|error| format!("output write: {error}"))
}
