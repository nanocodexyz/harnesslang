impl Projection<'_> {
    fn cx_wallet(&self) -> Vec<u8> {
        let mut out = Vec::new();
        let Some(wallet) = &self.program.wallet else {
            words(&mut out, &[ABSENT; 6]);
            return out;
        };
        let declared = self.source.items.iter().find_map(|item| match item {
            Item::Wallet(value) => Some(value), _ => None,
        }).expect("checked wallet has a declaration");
        assert_eq!(declared.name.text, wallet.name);
        assert_eq!(declared.spend.text, wallet.spend.name);
        assert_eq!(declared.charge.text, wallet.charge.name);
        assert_eq!(declared.payments.text, wallet.payments.name);
        assert_eq!(self.program.state[wallet.spent].name, ir::SPENT_FIELD);
        let tool = &self.program.tools[wallet.tool];
        assert_eq!(tool.name, wallet.name);
        assert_eq!(tool.params, vec![
            ir::Field { name: ir::WALLET_REQUIRED_PARAM.to_owned(), ty: ir::Type::Text },
            ir::Field { name: ir::WALLET_MAX_PARAM.to_owned(), ty: ir::Type::U64 },
        ]);
        assert_eq!(tool.defaults, vec![None, None]);
        assert_eq!(tool.returns, ir::Type::U64);
        assert_eq!(tool.effect, effect::EffectClass::External);
        assert!(tool.recoverable && !tool.paid);
        assert!(tool.attaches.is_none() && tool.jobs.is_none() && tool.spawn.is_none() && tool.fork.is_none() && tool.finds.is_none());
        assert_eq!(tool.interrupts, ir::Interrupts::default());
        words(&mut out, &[self.token(declared.name.at), self.bound(&wallet.spend)[0],
            self.bound(&wallet.charge)[0], self.bound(&wallet.payments)[0], count(wallet.tool), count(wallet.spent)]);
        assert_eq!(out.len(), 24);
        out
    }

    fn cx_state(&mut self) -> Vec<u8> {
        let mut out = Vec::new();
        let program = self.program;
        word(&mut out, count(program.state.len()));
        for field in &program.state {
            let first = self.types.len();
            self.ty(&field.ty, 0);
            let encoded = self.types.split_off(first);
            assert!(!encoded.is_empty() && encoded.len() % 20 == 0);
            let mut row = Vec::new();
            word(&mut row, tk_output_bytes(field.name.len()));
            tk_append(&mut row, field.name.as_bytes());
            tk_append(&mut row, &encoded);
            word(&mut out, tk_output_bytes(row.len()));
            tk_append(&mut out, &row);
        }
        out
    }

    fn cx_events(&self) -> Vec<u8> {
        let mut out = Vec::new();
        let events = &self.program.events;
        words(&mut out, &[u32::from(events.cancel), events.steers.as_ref().map_or(ABSENT, |bound| self.bound(bound)[0]),
            events.jobs.as_ref().map_or(ABSENT, |bound| self.bound(bound)[0]), u32::from(events.resume)]);
        assert_eq!(out.len(), 16);
        let model = self.program.model.as_ref().map_or(ir::Interrupts::default(), |model| model.interrupts);
        words(&mut out, &[u32::from(model.cancel), u32::from(model.steer), count(self.program.tools.len())]);
        for tool in &self.program.tools {
            words(&mut out, &[u32::from(tool.interrupts.cancel), u32::from(tool.interrupts.steer)]);
        }
        word(&mut out, count(self.program.codes.len()));
        for code in &self.program.codes {
            words(&mut out, &[u32::from(code.interrupts.cancel), u32::from(code.interrupts.steer)]);
        }
        out
    }
}

fn cx_frontier(source: &ast::Program) -> Vec<u8> {
    let mut out = Vec::new();
    for (ordinal, item) in source.items.iter().enumerate() {
        if matches!(item, Item::Invariant(_) | Item::Function(_) | Item::Handler(_) | Item::Hook(_)) {
            words(&mut out, &[item_kind(item), count(ordinal)]);
        }
    }
    out
}

fn cx_render(source: &ast::Program, before: &ir::Program, checked: Option<&(ir::Program, ir::Program)>, tokens: &[syntax::lexer::Lexeme], frontier: &[u8]) -> Vec<u8> {
    let Some((after_globals, program)) = checked else {
        assert!(source.items.iter().any(|item| matches!(item, Item::Spawn(_))));
        return gl_render(source, before, None, tokens, frontier);
    };
    assert!(!source.items.iter().any(|item| matches!(item, Item::Spawn(_))));
    let globals = gl_render(source, before, Some(after_globals), tokens, frontier);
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
        state.constants.insert(constant.name.clone(), state.token(value.name.at));
    }
    let wallet = state.cx_wallet();
    let fields = state.cx_state();
    let events = state.cx_events();
    let residual = cx_frontier(source);
    let sections = [&globals, &wallet, &fields, &events, &residual];
    let mut out = b"DCL5".to_vec();
    word(&mut out, 5);
    for section in sections { word(&mut out, tk_output_bytes(section.len())); }
    assert_eq!(out.len(), 28);
    for section in sections { tk_append(&mut out, section); }
    out
}
