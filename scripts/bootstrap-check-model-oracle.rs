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

include!(env!("HL_MODEL_SHARED"));

const STOP_REF: u32 = ABSENT - 1;
const ATTEMPT_REF: u32 = ABSENT - 2;
const DISPATCHED_REF: u32 = ABSENT - 3;
const REPLY_REF: u32 = ABSENT - 4;
const ENTRY_REF: u32 = ABSENT - 5;

impl Projection<'_> {
    fn definition(&self, id: usize) -> Option<&ast::TypeDef> {
        let sum = &self.program.sums[id];
        self.source.items.iter().find_map(|item| match item {
            Item::Type(value) if value.name.text == sum.name => Some(value),
            _ => None,
        })
    }

    fn sum_name(&self, id: usize) -> u32 {
        let model = &self.program.model;
        if id == ir::CALL { return ABSENT; }
        if id == ir::ENTRY { return if model.is_some() { ENTRY_REF } else { ABSENT }; }
        if id == ir::REPLY {
            return match self.source.items.iter().find_map(|item| match item { Item::Model(value) => value.reply.as_ref(), _ => None }) {
                Some(_) => self.token(self.definition(id).expect("custom reply has a type declaration").name.at),
                None => if model.is_some() { REPLY_REF } else { ABSENT },
            };
        }
        if let Some(window) = model.as_ref().and_then(|value| value.window.as_ref()) {
            if id == window.stop { return STOP_REF; }
            if id == window.attempt { return ATTEMPT_REF; }
        }
        if self.program.blobs.as_ref().is_some_and(|value| id == value.dispatched) { return DISPATCHED_REF; }
        self.token(self.definition(id).expect("remaining sum is a declared type").name.at)
    }

    fn names(&self, id: usize) -> Vec<u32> {
        match self.definition(id) {
            Some(definition) => match &definition.body {
                TypeBody::Variants(values) => values.iter().map(|value| self.token(value.name.at)).collect(),
                TypeBody::Values(values) => values.iter().map(|value| self.token(value.at)).collect(),
            },
            None => vec![ABSENT; self.program.sums[id].variants.len()],
        }
    }

    fn model(&self) -> Vec<u8> {
        let Some(model) = &self.program.model else { return Vec::new(); };
        let declared = self.source.items.iter().find_map(|item| match item {
            Item::Model(value) => Some(value), _ => None,
        }).expect("IR model has an AST declaration");
        let mut out = Vec::new();
        word(&mut out, self.token(declared.name.at));
        words(&mut out, &self.bound(&model.calls));
        word(&mut out, declared.reply.as_ref().map_or(ABSENT, |name| self.token(name.at)));
        let (calls, field) = model.calls_at();
        words(&mut out, &[count(calls), count(field), match model.wire {
            None => 0, Some(ir::Wire::Anthropic) => 1, Some(ir::Wire::Openai) => 2,
        }]);
        words(&mut out, &model.window.as_ref().map_or([ABSENT, 0, 0], |value| self.bound(&value.tokens)));
        words(&mut out, &[model.window.as_ref().map_or(ABSENT, |value| count(value.stop)),
            model.window.as_ref().map_or(ABSENT, |value| count(value.attempt)),
            self.program.notice.map_or(ABSENT, count)]);
        words(&mut out, &self.program.blobs.as_ref().map_or([ABSENT, 0, 0], |value| self.bound(&value.bytes)));
        words(&mut out, &[self.program.blobs.as_ref().map_or(ABSENT, |value| count(value.dispatched)),
            self.program.blobs.as_ref().map_or(ABSENT, |value| count(value.attached)), count(model.modes.len())]);
        assert_eq!(out.len(), 80);
        assert_eq!(declared.modes.len(), model.modes.len());
        for (name, value) in declared.modes.iter().zip(&model.modes) {
            assert_eq!(&name.text, value);
            word(&mut out, self.token(name.at));
        }
        out
    }

    fn settings(&mut self) -> Vec<u8> {
        let mut out = Vec::new();
        let program = self.program;
        let source = self.source;
        let Some(model) = &program.model else { word(&mut out, 0); return out; };
        let declared = source.items.iter().find_map(|item| match item {
            Item::Model(value) => Some(value), _ => None,
        }).expect("IR model has an AST declaration");
        assert_eq!(declared.settings.len(), model.settings.len());
        word(&mut out, count(model.settings.len()));
        for (source, setting) in declared.settings.iter().zip(&model.settings) {
            assert_eq!(source.name.text, setting.name);
            let first = self.types.len();
            self.ty(&setting.ty, 0);
            let encoded = self.types.split_off(first);
            words(&mut out, &[self.token(source.name.at), count(encoded.len())]);
            out.extend_from_slice(&encoded);
            match &setting.default {
                ir::Literal::U64(value) => { words(&mut out, &[1, 8]); out.extend_from_slice(&value.to_le_bytes()); }
                ir::Literal::Bool(value) => words(&mut out, &[2, 4, u32::from(*value)]),
                ir::Literal::Text(value) => {
                    words(&mut out, &[3, count(value.len())]); out.extend_from_slice(value.as_bytes());
                }
            }
        }
        out
    }

    fn sums(&mut self) -> Vec<u8> {
        let mut out = Vec::new();
        let program = self.program;
        for (id, sum) in program.sums.iter().enumerate() {
            words(&mut out, &[self.sum_name(id), u32::from(sum.kind == ir::SumKind::Text)]);
            let names = self.names(id);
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

    fn render(source: &ast::Program, program: &ir::Program, tokens: &[syntax::lexer::Lexeme], frontier: &[u8]) -> Vec<u8> {
        let mut state = Projection {
            source, program, tokens: tokens.iter().enumerate().map(|(i, token)| (token.at, count(i))).collect(),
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
        let model = state.model();
        let settings = state.settings();
        let mut out = b"DCL2".to_vec();
        words(&mut out, &[2, state.token(source.name.at), count(program.constants.len()), count(program.sums.len()),
            count(state.variants.len() / 16), count(state.fields.len() / 8), count(state.types.len() / 20),
            count(model.len()), count(settings.len()), count(frontier.len() / 8)]);
        for section in [&constants, &sums, &state.variants, &state.fields, &state.types, &model, &settings, &frontier.to_vec()] {
            assert!(out.len() + section.len() <= OUTPUT_BYTES_MAX);
            out.extend_from_slice(section);
        }
        out
    }
}

fn contains_climb(source: &ast::Program, tokens_max: usize) -> bool {
    let mut pending = Vec::new();
    for item in &source.items {
        match item {
            Item::Handler(value) => pending.push(&value.body),
            Item::Function(value) => pending.push(&value.body),
            Item::Hook(value) => pending.push(&value.body),
            _ => {}
        }
    }
    assert!(pending.len() <= tokens_max);
    for _ in 0..tokens_max {
        let Some(block) = pending.pop() else { return false; };
        assert!(block.statements.len() <= tokens_max);
        for statement in &block.statements {
            match statement {
                ast::Stmt::Climb(_) => return true,
                ast::Stmt::If { then, otherwise, .. } => {
                    pending.push(then);
                    if let Some(otherwise) = otherwise { pending.push(otherwise); }
                }
                ast::Stmt::Match { arms, .. } => {
                    assert!(arms.len() <= tokens_max);
                    pending.extend(arms.iter().map(|arm| &arm.body));
                }
                ast::Stmt::Loop { body, .. } | ast::Stmt::For { body, .. } |
                ast::Stmt::Inlined { body, .. } => pending.push(body),
                _ => {}
            }
            assert!(pending.len() <= tokens_max);
        }
    }
    assert!(pending.is_empty(), "AST block walk exceeds parsed token bound");
    false
}

fn frontier(source: &ast::Program) -> Vec<u8> {
    let mut out = Vec::new();
    for (ordinal, item) in source.items.iter().enumerate() {
        let kind = item_kind(item);
        let pending = match item {
            Item::Const(_) | Item::Type(_) => false,
            Item::Model(model) => !model.interrupts.is_empty(),
            _ => true,
        };
        if pending { words(&mut out, &[kind, count(ordinal)]); }
    }
    out
}

fn render(source: &str) -> (String, &'static str) {
    let tokens = match syntax::lexer::lex(source) {
        Ok(value) => value, Err(error) => return (diagnostic("lex_error", &error), "lex_error"),
    };
    let parsed = match syntax::parse(source) {
        Ok(value) => value, Err(error) => return (diagnostic("error", &error), "parse_error"),
    };
    if contains_climb(&parsed, tokens.len()) {
        return ("unsupported check prefix climb".to_owned(), "unsupported");
    }
    let frontier = frontier(&parsed);
    match actual::foundation(&parsed) {
        Ok(program) => {
            let status = if frontier.is_empty() { "ok" } else { "prefix" };
            (format!("{} {}", if status == "prefix" { "pf" } else { status }, hex(&Projection::render(&parsed, &program, &tokens, &frontier))), status)
        }
        Err(error) => (diagnostic("error", &error), "semantic_error"),
    }
}
