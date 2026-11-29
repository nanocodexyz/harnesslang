const PAYMENT_REF: u32 = ABSENT - 6;
const TOOL_HEADER_WORDS: usize = 8;

fn tk_output_bytes(value: usize) -> u32 {
    assert!(value <= OUTPUT_BYTES_MAX);
    u32::try_from(value).expect("output bound fits u32")
}

fn tk_append(out: &mut Vec<u8>, value: &[u8]) {
    assert!(value.len() <= OUTPUT_BYTES_MAX - out.len());
    out.extend_from_slice(value);
}

fn tk_literal(out: &mut Vec<u8>, value: Option<&ir::Literal>) {
    match value {
        None => words(out, &[0, 0]),
        Some(ir::Literal::U64(value)) => {
            words(out, &[1, 8]);
            tk_append(out, &value.to_le_bytes());
        }
        Some(ir::Literal::Bool(value)) => words(out, &[2, 4, u32::from(*value)]),
        Some(ir::Literal::Text(value)) => {
            words(out, &[3, count(value.len())]);
            tk_append(out, value.as_bytes());
        }
    }
}

impl Projection<'_> {
    fn tk_type(&mut self, value: &ir::Type) -> Vec<u8> {
        let first = self.types.len();
        self.ty(value, 0);
        self.types.split_off(first)
    }

    fn tk_params(&mut self, declared: &ast::Tool, checked: &ir::Tool, row: &mut Vec<u8>) {
        assert_eq!(checked.params.len(), declared.params.len() + usize::from(checked.paid));
        assert_eq!(checked.params.len(), checked.defaults.len());
        for (index, (param, default)) in checked.params.iter().zip(&checked.defaults).enumerate() {
            let name = if index < declared.params.len() {
                assert_eq!(param.name, declared.params[index].name.text);
                self.token(declared.params[index].name.at)
            } else {
                assert!(checked.paid);
                assert_eq!(param.name, ir::PAYMENT_PARAM);
                assert_eq!(param.ty, ir::Type::Text);
                assert!(matches!(default, Some(ir::Literal::Text(value)) if value.is_empty()));
                PAYMENT_REF
            };
            let encoded = self.tk_type(&param.ty);
            words(row, &[name, count(encoded.len())]);
            tk_append(row, &encoded);
            tk_literal(row, default.as_ref());
        }
    }

    fn tools(&mut self) -> Vec<u8> {
        let declarations: Vec<_> = self.source.items.iter().filter_map(|item| match item {
            Item::Tool(value) => Some(value), _ => None,
        }).collect();
        let program = self.program;
        assert_eq!(declarations.len(), program.tools.len());
        assert!(declarations.len() <= self.tokens.len());
        let mut out = Vec::new();
        word(&mut out, count(declarations.len()));
        for (declared, checked) in declarations.iter().zip(&program.tools) {
            assert_eq!(declared.name.text, checked.name);
            assert_eq!(declared.effect, checked.effect);
            let returns = self.tk_type(&checked.returns);
            let effect = match checked.effect {
                effect::EffectClass::None => 0,
                effect::EffectClass::Idempotent => 1,
                effect::EffectClass::External => 2,
            };
            let mut row = Vec::new();
            words(&mut row, &[self.token(declared.name.at), count(checked.params.len()), count(returns.len()),
                checked.attaches.as_ref().map_or(ABSENT, |value| self.bound(value)[0]), effect,
                u32::from(checked.recoverable), checked.jobs.as_ref().map_or(ABSENT, |value| self.bound(value)[0]),
                u32::from(checked.paid)]);
            assert_eq!(row.len(), TOOL_HEADER_WORDS * 4);
            tk_append(&mut row, &returns);
            self.tk_params(declared, checked, &mut row);
            word(&mut out, u32::try_from(row.len()).expect("output bound fits u32"));
            tk_append(&mut out, &row);
        }
        out
    }
}
