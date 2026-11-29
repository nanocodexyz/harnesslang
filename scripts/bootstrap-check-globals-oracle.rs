const FORK_TURN_REF: u32 = ABSENT - 7;

impl Projection<'_> {
    fn gl_forks(&self, regular: usize) -> Vec<u8> {
        let declared: Vec<_> = self.source.items.iter().filter_map(|item| match item {
            Item::Fork(value) => Some(value), _ => None,
        }).collect();
        assert_eq!(self.program.tools.len(), regular + declared.len());
        let mut out = Vec::new();
        word(&mut out, count(declared.len()));
        for (index, value) in declared.iter().enumerate() {
            let checked = &self.program.tools[regular + index];
            assert_eq!(value.name.text, checked.name);
            let mode = match checked.fork.expect("actual fork pass creates fork tool") {
                ir::ForkAt::Latest => 0, ir::ForkAt::Turn => 1,
            };
            assert_eq!(value.at.text, if mode == 0 { "latest" } else { "turn" });
            assert_eq!(checked.params.len(), mode as usize);
            assert_eq!(checked.defaults, vec![None; mode as usize]);
            if mode == 1 {
                assert_eq!(checked.params[0].name, ir::FORK_TURN);
                assert_eq!(checked.params[0].ty, ir::Type::U64);
                assert_eq!(FORK_TURN_REF, ABSENT - 7);
            }
            assert_eq!(checked.returns, ir::Type::Text);
            assert_eq!(checked.effect, effect::EffectClass::External);
            assert!(checked.attaches.is_none() && checked.jobs.is_none() && checked.spawn.is_none() && checked.finds.is_none());
            assert!(!checked.recoverable && !checked.paid);
            assert_eq!(checked.interrupts, ir::Interrupts::default());
            words(&mut out, &[self.token(value.name.at), mode]);
        }
        out
    }

    fn gl_codes(&self) -> Vec<u8> {
        let declared: Vec<_> = self.source.items.iter().filter_map(|item| match item {
            Item::Code(value) => Some(value), _ => None,
        }).collect();
        assert_eq!(declared.len(), self.program.codes.len());
        let mut out = Vec::new();
        word(&mut out, count(declared.len()));
        for (value, checked) in declared.iter().zip(&self.program.codes) {
            assert_eq!(value.name.text, checked.name);
            assert_eq!(checked.interrupts, ir::Interrupts::default());
            let mut row = Vec::new();
            words(&mut row, &[self.token(value.name.at), count(checked.tools.len())]);
            for id in &checked.tools { word(&mut row, count(*id)); }
            for limit in [&checked.calls, &checked.parallel, &checked.timers, &checked.timer_ms, &checked.journal_bytes, &checked.yield_ms] {
                word(&mut row, self.bound(limit)[0]);
            }
            let waits = match &checked.waits {
                None => ABSENT,
                Some(waits) => {
                    assert_eq!(*waits, ir::Waits::new(waits.name.clone()));
                    let field = value.fields.iter().find(|field| field.key.text == actual::WAITS_FIELD).expect("actual wait field");
                    assert_eq!(field.value.text, waits.name);
                    self.token(field.value.at)
                }
            };
            word(&mut row, waits);
            word(&mut out, tk_output_bytes(row.len()));
            tk_append(&mut out, &row);
        }
        out
    }

    fn gl_listings(&mut self) -> Vec<u8> {
        let source = self.source;
        let program = self.program;
        let declared: Vec<_> = source.items.iter().filter_map(|item| match item {
            Item::Listing(value) => Some(value), _ => None,
        }).collect();
        assert_eq!(declared.len(), program.listings.len());
        let mut out = Vec::new();
        word(&mut out, count(declared.len()));
        for (value, checked) in declared.iter().zip(&program.listings) {
            assert_eq!(value.name.text, checked.name);
            let effect = match checked.effect {
                effect::EffectClass::None => 0, effect::EffectClass::Idempotent => 1, effect::EffectClass::External => 2,
            };
            let mut row = Vec::new();
            words(&mut row, &[self.token(value.name.at), self.bound(&checked.bound)[0], effect,
                u32::from(checked.paid), count(checked.params.len())]);
            self.gl_params(&value.params, &checked.params, &checked.defaults, checked.paid, &mut row);
            word(&mut out, tk_output_bytes(row.len()));
            tk_append(&mut out, &row);
        }
        out
    }

    fn gl_finds(&self, regular: usize) -> Vec<u8> {
        assert!(regular <= self.program.tools.len());
        let mut out = Vec::new();
        let found = self.program.tools[..regular].iter().filter(|tool| tool.finds.is_some()).count();
        word(&mut out, count(found));
        for (id, tool) in self.program.tools[..regular].iter().enumerate() {
            if let Some(listing) = tool.finds { words(&mut out, &[count(id), count(listing)]); }
        }
        out
    }
}

fn gl_render(source: &ast::Program, before: &ir::Program, checked: Option<&ir::Program>, tokens: &[syntax::lexer::Lexeme], frontier: &[u8]) -> Vec<u8> {
    let base = Projection::render(source, before, tokens, frontier);
    let Some(program) = checked else { return base; };
    assert!(!source.items.iter().any(|item| matches!(item, Item::Spawn(_))));
    let mut state = Projection {
        source, program, tokens: tokens.iter().enumerate().map(|(i, token)| (token.at, count(i))).collect(),
        constants: BTreeMap::new(), variants: Vec::new(), fields: Vec::new(), types: Vec::new(),
    };
    let declared: Vec<_> = source.items.iter().filter_map(|item| match item {
        Item::Const(value) => Some(value), _ => None,
    }).collect();
    assert_eq!(declared.len(), program.constants.len());
    for (value, constant) in declared.iter().zip(&program.constants) {
        assert_eq!(value.name.text, constant.name);
        let token = state.token(value.name.at);
        state.constants.insert(constant.name.clone(), token);
    }
    let forks = state.gl_forks(before.tools.len());
    let codes = state.gl_codes();
    let listings = state.gl_listings();
    let finds = state.gl_finds(before.tools.len());
    let sections = [&base, &forks, &codes, &listings, &finds];
    let mut out = b"DCL4".to_vec();
    word(&mut out, 4);
    for section in sections { word(&mut out, tk_output_bytes(section.len())); }
    for section in sections { tk_append(&mut out, section); }
    out
}
