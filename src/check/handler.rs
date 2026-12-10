use crate::check::{
    ALLOW, CANCELLED_READ, Checked, DENY, EVENT_JOB, EVENT_RESUME, EVENT_STEER, Globals,
    JOB_PARAMETER, JOBS_READ, JOIN, RESPOND, STEER_PARAMETER, STEERS_READ, WILDCARD, bound, error,
    quoted, resolve,
};
use crate::effect::EffectClass;
use crate::ir::{
    self, BinaryOp, Durability, Expr, Kept, LocalId, Site, SiteClass, SiteKind, Stmt, Type,
};
use crate::syntax::Position;
use crate::syntax::ast;

mod forked;
mod hooks;
mod paid;
mod pure;

pub use pure::function as pure_function;

pub use paid::value_field_name;

pub use forked::forked;

struct Checker<'a> {
    program: &'a ir::Program,
    globals: &'a Globals,
    locals: Vec<ir::Field>,
    scopes: Vec<Vec<(String, LocalId)>>,
    sites: Vec<Site>,
    returns: Type,
    reads_events: bool,
    in_hook: bool,
    spawn_subject: bool,
    lane_answer: Option<Option<ir::Answer>>,
    side: Option<String>,
    forked: bool,
    used: std::collections::BTreeSet<ast::HookKind>,
    paid_sites: std::collections::BTreeSet<usize>,
    pure: Option<String>,
    vars: std::collections::BTreeSet<LocalId>,
    owned: std::collections::BTreeSet<LocalId>,
    set_names: std::collections::BTreeSet<String>,
}

pub fn check(
    program: &ir::Program,
    globals: &Globals,
    definition: &ast::Handler,
) -> Checked<(ir::Handler, std::collections::BTreeSet<ast::HookKind>)> {
    let returns = resolve(program, globals, &definition.returns)?;
    let mut checker = Checker {
        program,
        globals,
        locals: Vec::new(),
        scopes: vec![Vec::new()],
        sites: Vec::new(),
        returns: returns.clone(),
        reads_events: false,
        in_hook: false,
        spawn_subject: false,
        lane_answer: None,
        side: definition.side.then(|| definition.name.text.clone()),
        forked: false,
        used: std::collections::BTreeSet::new(),
        paid_sites: std::collections::BTreeSet::new(),
        pure: None,
        vars: std::collections::BTreeSet::new(),
        owned: std::collections::BTreeSet::new(),
        set_names: std::collections::BTreeSet::new(),
    };
    let mut params = Vec::new();
    for param in &definition.params {
        let ty = resolve(program, globals, &param.ty)?;
        if ty.holds_blob(program) {
            return error(
                param.ty.at(),
                format!(
                    "parameter '{}' of handler '{}' cannot hold a blob: a blob comes from a tool",
                    param.name.text, definition.name.text
                ),
            );
        }
        params.push(checker.declare(&param.name, ty)?);
    }
    let requires = match &definition.requires {
        Some(condition) => Some(checker.condition(
            condition,
            &format!("the requires of handler '{}'", definition.name.text),
        )?),
        None => None,
    };
    checker.reads_events = !definition.side;
    let mut body = if definition.side {
        Vec::new()
    } else {
        checker.opening(&params, definition.body.at)?
    };
    let (rest, returned) = checker.block(&definition.body)?;
    body.extend(rest);
    if !returned {
        return error(
            definition.body.at,
            format!(
                "handler '{}' can reach its end without returning",
                definition.name.text
            ),
        );
    }
    let mut handler = ir::Handler {
        name: definition.name.text.clone(),
        params,
        returns,
        requires,
        locals: std::mem::take(&mut checker.locals),
        sites: std::mem::take(&mut checker.sites),
        body,
        worst: ir::worst::WorstCase::default(),
    };
    handler.worst = ir::worst::compute(program, &handler).map_err(|overflow| {
        crate::syntax::Diagnostic::new(
            definition.name.at,
            format!(
                "handler '{}': worst-case {} overflow u64 (loops: {})",
                definition.name.text,
                overflow.measure,
                ir::worst::Cost {
                    total: 0,
                    loops: overflow.loops
                }
                .describe_loops()
            ),
        )
    })?;
    Ok((handler, checker.used))
}

pub fn invariant(
    program: &ir::Program,
    globals: &Globals,
    definition: &ast::Invariant,
) -> Checked<ir::Invariant> {
    let mut checker = Checker {
        program,
        globals,
        locals: Vec::new(),
        scopes: vec![Vec::new()],
        sites: Vec::new(),
        returns: Type::Bool,
        reads_events: false,
        in_hook: false,
        spawn_subject: false,
        lane_answer: None,
        side: None,
        forked: false,
        used: std::collections::BTreeSet::new(),
        paid_sites: std::collections::BTreeSet::new(),
        pure: None,
        vars: std::collections::BTreeSet::new(),
        owned: std::collections::BTreeSet::new(),
        set_names: std::collections::BTreeSet::new(),
    };
    let condition = checker.condition(
        &definition.condition,
        &format!("invariant '{}'", definition.name.text),
    )?;
    Ok(ir::Invariant {
        name: definition.name.text.clone(),
        condition,
    })
}

impl<'a> Checker<'a> {
    fn new(program: &'a ir::Program, globals: &'a Globals, returns: Type) -> Self {
        Self {
            program,
            globals,
            locals: Vec::new(),
            scopes: vec![Vec::new()],
            sites: Vec::new(),
            returns,
            reads_events: false,
            in_hook: false,
            spawn_subject: false,
            lane_answer: None,
            side: None,
            forked: false,
            used: std::collections::BTreeSet::new(),
            paid_sites: std::collections::BTreeSet::new(),
            pure: None,
            vars: std::collections::BTreeSet::new(),
            owned: std::collections::BTreeSet::new(),
            set_names: std::collections::BTreeSet::new(),
        }
    }
}

impl Checker<'_> {
    fn condition(&mut self, condition: &ast::Expr, what: &str) -> Checked<Expr> {
        let at = condition.at();
        let mut out = Vec::new();
        let (value, ty) = self.expr(condition, Some(&Type::Bool), &mut out)?;
        self.expect(at, &Type::Bool, &ty)?;
        if !out.is_empty() {
            return error(at, format!("{what} must be pure: it calls an effect"));
        }
        Ok(value)
    }

    fn type_name(&self, ty: &Type) -> String {
        ty.name(self.program)
    }

    fn lookup(&self, name: &str) -> Option<LocalId> {
        self.scopes
            .iter()
            .rev()
            .flat_map(|scope| scope.iter().rev())
            .find(|(bound, _)| bound == name)
            .map(|(_, local)| *local)
    }

    fn declare(&mut self, name: &ast::Name, ty: Type) -> Checked<LocalId> {
        if name.text.starts_with(WILDCARD) && !name.text.starts_with(crate::check::climb::PREFIX) {
            return error(
                name.at,
                format!("'{}': names starting with '_' are reserved", name.text),
            );
        }
        if self.lookup(&name.text).is_some() {
            return error(
                name.at,
                format!("'{}' is already bound in this handler", name.text),
            );
        }
        if self.program.events.cancel && name.text == CANCELLED_READ {
            return error(
                name.at,
                format!("'{CANCELLED_READ}' is the cancel event's read: choose another name"),
            );
        }
        if self.globals.fields.contains_key(&name.text)
            || self.globals.constants.contains_key(&name.text)
        {
            return error(
                name.at,
                format!("'{}' is already a state field or constant", name.text),
            );
        }
        if self.globals.effect(&name.text) {
            return error(
                name.at,
                format!("'{}' is already a tool, listing or model", name.text),
            );
        }
        if self.globals.functions.contains_key(&name.text) {
            return error(name.at, format!("'{}' is already a fn", name.text));
        }
        if self.pure.is_none() && ty.holds_bytes(self.program) {
            return error(
                name.at,
                format!(
                    "'{}' would hold bytes, which live only inside pure fns",
                    name.text
                ),
            );
        }
        Ok(self.bind(name.text.clone(), ty))
    }

    fn bind(&mut self, name: String, ty: Type) -> LocalId {
        let local = self.locals.len();
        self.locals.push(ir::Field {
            name: name.clone(),
            ty,
        });
        self.scopes
            .last_mut()
            .expect("a handler always has a scope")
            .push((name, local));
        local
    }

    fn take(
        &mut self,
        at: Position,
        events: &ast::Name,
        out: &mut Vec<Stmt>,
    ) -> Checked<(Expr, Type)> {
        let (taken, read, event, parameter) = match events.text.as_str() {
            STEERS_READ => (ir::Taken::Steers, STEERS_READ, EVENT_STEER, STEER_PARAMETER),
            JOBS_READ => (ir::Taken::Jobs, JOBS_READ, EVENT_JOB, JOB_PARAMETER),
            other => {
                return error(
                    events.at,
                    format!("'take' reads '{STEERS_READ}' or '{JOBS_READ}', found '{other}'"),
                );
            }
        };
        let Some(ty) = self.program.events.taken_type(taken) else {
            return error(
                at,
                format!(
                    "'take {read}' needs 'on {event}({parameter}: text) bound N' on the harness"
                ),
            );
        };
        self.events_readable(at, &format!("take {read}"))?;
        let local = self.locals.len();
        self.locals.push(ir::Field {
            name: format!("{WILDCARD}take{local}"),
            ty: ty.clone(),
        });
        out.push(Stmt::Take {
            result: local,
            taken,
        });
        Ok((Expr::Local(local), ty))
    }

    fn events_readable(&self, at: Position, what: &str) -> Checked<()> {
        if self.reads_events {
            return Ok(());
        }
        if let Some(side) = &self.side {
            return error(
                at,
                format!(
                    "side handler '{side}' cannot read '{what}': a side question is not a turn, so it takes no events"
                ),
            );
        }
        error(
            at,
            format!("'{what}' reads the turn's events, so it belongs in a handler's body"),
        )
    }

    fn temporary(&mut self, site: usize, ty: Type) -> LocalId {
        let local = self.locals.len();
        self.locals.push(ir::Field {
            name: format!("{WILDCARD}site{site}"),
            ty,
        });
        local
    }

    fn scoped<T>(&mut self, body: impl FnOnce(&mut Self) -> Checked<T>) -> Checked<T> {
        self.scopes.push(Vec::new());
        let result = body(self);
        self.scopes.pop().expect("every pushed scope is popped");
        result
    }

    fn block(&mut self, block: &ast::Block) -> Checked<(Vec<Stmt>, bool)> {
        self.scoped(|checker| {
            let mut out = Vec::new();
            let mut returned = false;
            for statement in &block.statements {
                if returned {
                    return error(
                        statement_at(statement),
                        "statement is unreachable after a return",
                    );
                }
                returned = checker.statement(statement, &mut out)?;
            }
            Ok((out, returned))
        })
    }

    fn expect(&self, at: Position, wanted: &Type, found: &Type) -> Checked<()> {
        if wanted == found {
            return Ok(());
        }
        error(
            at,
            format!(
                "expected {}, found {}",
                self.type_name(wanted),
                self.type_name(found)
            ),
        )
    }

    fn state_field(&self, name: &ast::Name, action: &str) -> Checked<ir::FieldId> {
        if let Some(field) = self.globals.fields.get(&name.text) {
            return Ok(*field);
        }
        if self.lookup(&name.text).is_some() {
            return error(
                name.at,
                format!(
                    "cannot {action} '{}': it is a local binding, and only state fields change",
                    name.text
                ),
            );
        }
        error(
            name.at,
            format!("cannot {action} '{}': unknown state field", name.text),
        )
    }

    fn list_field(&self, name: &ast::Name, action: &str) -> Checked<(ir::FieldId, Type)> {
        let field = self.state_field(name, action)?;
        let Type::List { element, .. } = &self.program.state[field].ty else {
            return error(
                name.at,
                format!("cannot {action} '{}': it is not a list", name.text),
            );
        };
        Ok((field, (**element).clone()))
    }

    fn side_writes(&self, statement: &ast::Stmt) -> Checked<()> {
        self.forked_statement(statement)?;
        let Some(side) = &self.side else {
            return Ok(());
        };
        let what = match statement {
            ast::Stmt::Assign { name, .. } => format!("assign to '{}'", name.text),
            ast::Stmt::Push { list, .. } => format!("push onto '{}'", list.text),
            ast::Stmt::Clear { list, .. } => format!("clear '{}'", list.text),
            ast::Stmt::Keep { list, .. } => format!("keep the end of '{}'", list.text),
            ast::Stmt::KeepBlobs { list, .. } => format!("keep the blobs of '{}'", list.text),
            ast::Stmt::Rewrite { list, .. } => format!("rewrite '{}'", list.text),
            ast::Stmt::For { parallel: true, .. } => "dispatch a parallel for".to_owned(),
            _ => return Ok(()),
        };
        error(
            statement_at(statement),
            format!(
                "side handler '{side}' cannot {what}: a side question reads the session's state at its last finished turn and changes none of it"
            ),
        )
    }

    fn side_call(&self, callee: &ast::Name) -> Checked<()> {
        self.forked_call(callee)?;
        let Some(side) = &self.side else {
            return Ok(());
        };
        let name = callee.text.as_str();
        let what = if let Some(&tool) = self.globals.tools.get(name) {
            let tool = &self.program.tools[tool];
            if tool.effect == EffectClass::None {
                return Ok(());
            }
            let kind = if tool.spawn.is_some() {
                "spawn tool"
            } else {
                "tool"
            };
            format!("call {kind} '{name}' of effect {}", tool.effect.name())
        } else if self.globals.codes.contains_key(name) {
            format!("run code tool '{name}'")
        } else if self.globals.listings.contains_key(name) {
            format!("read listing '{name}'")
        } else if ["dispatch", "wait", "hold", "suspend", "now", "random", JOIN].contains(&name) {
            format!("call '{name}'")
        } else {
            return Ok(());
        };
        error(
            callee.at,
            format!(
                "side handler '{side}' cannot {what}: a side question is journaled nowhere, so it calls only the model and tools of effect none"
            ),
        )
    }

    fn statement(&mut self, statement: &ast::Stmt, out: &mut Vec<Stmt>) -> Checked<bool> {
        self.side_writes(statement)?;
        self.pure_statement(statement)?;
        match statement {
            ast::Stmt::Var { name, ty, value } => self.var_statement(name, ty.as_ref(), value, out),
            ast::Stmt::SetIndex {
                at,
                list,
                index,
                value,
            } => self.set_index(*at, list, index, value, out),
            ast::Stmt::Let { name, ty, value } => {
                let wanted = match ty {
                    Some(ty) => Some(pure::resolve_local(self.program, self.globals, ty)?),
                    None => None,
                };
                let at = value.at();
                let (value, ty) = self.expr(value, wanted.as_ref(), out)?;
                if let Some(wanted) = &wanted {
                    self.expect(at, wanted, &ty)?;
                }
                let local = self.declare(name, ty)?;
                out.push(Stmt::Let { local, value });
                Ok(false)
            }
            ast::Stmt::Assign { name, value } => {
                if let Some(done) = self.assign_local(name, value, out)? {
                    return Ok(done);
                }
                let field = self.state_field(name, "assign to")?;
                let wanted = self.program.state[field].ty.clone();
                let at = value.at();
                let (value, ty) = self.expr(value, Some(&wanted), out)?;
                self.expect(at, &wanted, &ty)?;
                out.push(Stmt::Assign { field, value });
                Ok(false)
            }
            ast::Stmt::Push { list, value, .. } => {
                if let Some(done) = self.push_local(list, value, out)? {
                    return Ok(done);
                }
                let (field, element) = self.list_field(list, "push onto")?;
                let at = value.at();
                let (value, ty) = self.expr(value, Some(&element), out)?;
                self.expect(at, &element, &ty)?;
                out.push(Stmt::Push { field, value });
                Ok(false)
            }
            ast::Stmt::Clear { at, list } => {
                let (field, element) = self.list_field(list, "clear")?;
                let compacts = element == Type::Sum(ir::ENTRY);
                self.compaction(ast::HookKind::PreCompact, compacts, *at, out)?;
                out.push(Stmt::Shrink {
                    field,
                    kept: Kept::Nothing,
                });
                self.compaction(ast::HookKind::PostCompact, compacts, *at, out)?;
                Ok(false)
            }
            ast::Stmt::Keep {
                at: keep_at,
                list,
                count,
                first,
            } => {
                let (field, element) = self.list_field(list, "keep the end of")?;
                let compacts = element == Type::Sum(ir::ENTRY);
                self.compaction(ast::HookKind::PreCompact, compacts, *keep_at, out)?;
                let at = count.at();
                let (count, ty) = self.expr(count, Some(&Type::U64), out)?;
                self.expect(at, &Type::U64, &ty)?;
                let kept = match first {
                    None => Kept::Last(count),
                    Some(first) => {
                        let at = first.at();
                        let (first, ty) = self.expr(first, Some(&element), out)?;
                        self.expect(at, &element, &ty)?;
                        Kept::LastAfter { count, first }
                    }
                };
                out.push(Stmt::Shrink { field, kept });
                self.compaction(ast::HookKind::PostCompact, compacts, *keep_at, out)?;
                Ok(false)
            }
            ast::Stmt::Rewrite { at, list, arms } => {
                let rewrite = self.rewrite(*at, list, arms)?;
                out.push(rewrite);
                Ok(false)
            }
            ast::Stmt::KeepBlobs { at, list, count } => {
                let (field, element) = self.list_field(list, "keep the blobs of")?;
                if self.program.blobs.is_none() || element != Type::Sum(ir::ENTRY) {
                    return error(
                        *at,
                        format!(
                            "'keep {} blobs' keeps the newest blobs of a context: it needs a list<entry, _> and a tool that returns a blob",
                            list.text
                        ),
                    );
                }
                let count =
                    super::bound(self.program, self.globals, count, "the blobs a keep leaves")?;
                out.push(Stmt::KeepBlobs { field, count });
                Ok(false)
            }
            ast::Stmt::If {
                condition,
                then,
                otherwise,
                ..
            } => self.if_statement(condition, then, otherwise.as_ref(), out),
            ast::Stmt::Match { at, subject, arms } => self.match_statement(*at, subject, arms, out),
            ast::Stmt::Loop {
                name,
                bound: limit,
                guard: Some(guard),
                body,
                ..
            } => self.while_statement(name, limit, guard, body, out),
            ast::Stmt::Loop {
                name,
                bound: limit,
                body,
                ..
            } => self.loop_statement(name, limit, body, out),
            ast::Stmt::For {
                at,
                name,
                list,
                parallel,
                body,
            } => {
                if *parallel {
                    self.parallel_statement(*at, name, list, body, out)
                } else {
                    self.for_statement(name, list, body, out)
                }
            }
            ast::Stmt::Return {
                at: return_at,
                value,
            } => {
                if self.pure.is_none() {
                    self.lifecycle(ast::HookKind::Stop, Vec::new(), *return_at, out)?;
                }
                let wanted = self.returns.clone();
                let at = value.at();
                let (value, ty) = self.expr(value, Some(&wanted), out)?;
                self.expect(at, &wanted, &ty)?;
                out.push(Stmt::Finish { value });
                Ok(true)
            }
            ast::Stmt::Inlined {
                arguments,
                body,
                sees_caller,
                ..
            } => self.inlined(arguments, body, *sees_caller, out),
            ast::Stmt::Climb(_) | ast::Stmt::Yield { .. } => {
                panic!("climbs are expanded before handlers are lowered")
            }
            ast::Stmt::Call { callee, .. }
                if callee.text == DENY || callee.text == ALLOW || callee.text == RESPOND =>
            {
                error(
                    callee.at,
                    format!(
                        "'{}' decides the call of a 'before tool' or 'after tool' block: nothing follows it, and an if or match that holds it ends its block",
                        callee.text
                    ),
                )
            }
            ast::Stmt::Call { callee, .. } => {
                panic!(
                    "fn calls are inlined before checking, yet '{}' is still a call",
                    callee.text
                )
            }
        }
    }

    fn inlined(
        &mut self,
        arguments: &[(ast::Param, ast::Expr)],
        body: &ast::Block,
        sees_caller: bool,
        out: &mut Vec<Stmt>,
    ) -> Checked<bool> {
        if sees_caller {
            return self.scoped_block(arguments, body, out);
        }
        let mut parameters = Vec::with_capacity(arguments.len());
        for (param, argument) in arguments {
            let wanted = resolve(self.program, self.globals, &param.ty)?;
            let at = argument.at();
            let (value, ty) = self.expr(argument, Some(&wanted), out)?;
            self.expect(at, &wanted, &ty)?;
            let caller = std::mem::replace(&mut self.scopes, vec![parameters]);
            let declared = self.declare(&param.name, ty);
            let mut own = std::mem::replace(&mut self.scopes, caller);
            parameters = own.pop().expect("the fn's parameters are its one scope");
            assert!(own.is_empty(), "declaring a parameter adds no scope");
            out.push(Stmt::Let {
                local: declared?,
                value,
            });
        }
        let caller = std::mem::replace(&mut self.scopes, vec![parameters]);
        let checked = self.block(body);
        let own = std::mem::replace(&mut self.scopes, caller);
        assert_eq!(own.len(), 1, "a fn body leaves only its parameters' scope");
        let (statements, returned) = checked?;
        out.extend(statements);
        Ok(returned)
    }

    fn scoped_block(
        &mut self,
        arguments: &[(ast::Param, ast::Expr)],
        body: &ast::Block,
        out: &mut Vec<Stmt>,
    ) -> Checked<bool> {
        let mut values = Vec::with_capacity(arguments.len());
        for (param, argument) in arguments {
            let wanted = resolve(self.program, self.globals, &param.ty)?;
            let at = argument.at();
            let (value, ty) = self.expr(argument, Some(&wanted), out)?;
            self.expect(at, &wanted, &ty)?;
            values.push((param, value, ty));
        }
        let depth = self.scopes.len();
        self.scopes.push(Vec::new());
        let mut declared = Ok(());
        for (param, value, ty) in values {
            match self.declare(&param.name, ty) {
                Ok(local) => out.push(Stmt::Let { local, value }),
                Err(failure) => {
                    declared = Err(failure);
                    break;
                }
            }
        }
        let checked = declared.and_then(|()| self.block(body));
        self.scopes
            .pop()
            .expect("the scoped block's own scope is popped");
        assert_eq!(
            self.scopes.len(),
            depth,
            "a scoped block leaves its caller's scopes"
        );
        let (statements, returned) = checked?;
        out.extend(statements);
        Ok(returned)
    }

    fn if_statement(
        &mut self,
        condition: &ast::Expr,
        then: &ast::Block,
        otherwise: Option<&ast::Block>,
        out: &mut Vec<Stmt>,
    ) -> Checked<bool> {
        let at = condition.at();
        let (condition, ty) = self.expr(condition, Some(&Type::Bool), out)?;
        self.expect(at, &Type::Bool, &ty)?;
        let (then, then_returns) = self.block(then)?;
        let (otherwise, otherwise_returns) = match otherwise {
            Some(block) => self.block(block)?,
            None => (Vec::new(), false),
        };
        out.push(Stmt::If {
            condition,
            then,
            otherwise,
        });
        Ok(then_returns && otherwise_returns)
    }

    fn loop_statement(
        &mut self,
        name: &ast::Name,
        limit: &ast::Name,
        body: &ast::Block,
        out: &mut Vec<Stmt>,
    ) -> Checked<bool> {
        let limit = bound(
            self.program,
            self.globals,
            limit,
            &format!("loop '{}'", name.text),
        )?;
        let (index, body) = self.scoped(|checker| {
            let index = checker.declare(name, Type::U64)?;
            Ok((index, checker.block(body)?.0))
        })?;
        out.push(Stmt::Loop {
            index,
            bound: limit,
            body,
        });
        Ok(false)
    }

    fn for_statement(
        &mut self,
        name: &ast::Name,
        list: &ast::Expr,
        body: &ast::Block,
        out: &mut Vec<Stmt>,
    ) -> Checked<bool> {
        let at = list.at();
        let (list, ty) = self.expr(list, None, out)?;
        let Type::List { element, capacity } = ty else {
            return error(
                at,
                format!("'for' walks a list, not {}", self.type_name(&ty)),
            );
        };
        let (item, body) = self.scoped(|checker| {
            let item = checker.declare(name, *element)?;
            Ok((item, checker.block(body)?.0))
        })?;
        out.push(Stmt::For {
            item,
            list,
            bound: capacity,
            body,
        });
        Ok(false)
    }

    fn parallel_statement(
        &mut self,
        at: Position,
        name: &ast::Name,
        list: &ast::Expr,
        body: &ast::Block,
        out: &mut Vec<Stmt>,
    ) -> Checked<bool> {
        if let Some(code) = self.globals.codes.keys().next() {
            return error(
                at,
                format!(
                    "a parallel for dispatches tool calls at once, but code '{code}' makes a dispatch able to run a cell, which runs one at a time with its journal: use a sequential for"
                ),
            );
        }
        self.forked_parallel(at)?;
        let answers = self.dispatch_hooks().contains(&ast::HookKind::BeforeTool);
        if answers {
            self.answered_parallel(at)?;
        }
        let list_at = list.at();
        let (list, ty) = self.expr(list, None, out)?;
        let Type::List { element, capacity } = ty else {
            return error(
                list_at,
                format!("'for' walks a list, not {}", self.type_name(&ty)),
            );
        };
        let (match_at, subject, arms) = parallel_body(at, name, body)?;
        for arm in arms {
            for statement in &arm.body.statements {
                self.lane_statement(statement)?;
            }
        }
        if answers {
            self.lane_answer = Some(None);
        }
        let scoped = self.scoped(|checker| {
            let item = checker.declare(name, *element)?;
            let mut lowered = Vec::new();
            let returned = checker.match_statement(match_at, subject, arms, &mut lowered)?;
            assert!(!returned, "the arms of a parallel for only push");
            Ok((item, lowered))
        });
        let answer = self.lane_answer.take().flatten();
        let (item, lowered) = scoped?;
        assert_eq!(
            answer.is_some(),
            answers,
            "a parallel for under a before tool block answers"
        );
        let at_dispatch = lowered
            .iter()
            .position(|statement| matches!(statement, Stmt::Effect { .. }))
            .expect("a parallel for's match dispatches");
        let (prelude, rest) = lowered.split_at(at_dispatch);
        assert!(
            prelude
                .iter()
                .all(|statement| matches!(statement, Stmt::Let { .. } | Stmt::Assign { .. })),
            "only an after tool hook's bindings come before a parallel for's dispatch, found {prelude:?}"
        );
        let [Stmt::Effect { site, args, result }, after @ ..] = rest else {
            unreachable!("the dispatch was found at this position");
        };
        assert_eq!(
            self.sites[*site].kind,
            SiteKind::Dispatch,
            "a parallel for dispatches"
        );
        assert!(
            prelude.is_empty() || args.len() == 1,
            "a hooked dispatch passes one call"
        );
        assert!(
            !prelude.is_empty()
                || matches!(args.as_slice(), [Expr::Local(local)] if *local == item),
            "a parallel for dispatches its own item"
        );
        let args = vec![Expr::Local(item)];
        let mut tail = prelude.to_vec();
        tail.extend_from_slice(after);
        let tail = tail.as_slice();
        if let Some(what) = self.lane_refusal(tail) {
            return error(
                match_at,
                format!(
                    "the arms of a parallel for run after its batch, one call after another, so they cannot {what}"
                ),
            );
        }
        out.push(Stmt::Parallel(ir::Parallel {
            item,
            list,
            bound: capacity,
            site: *site,
            args: args.clone(),
            result: *result,
            body: tail.to_vec(),
            answer,
        }));
        Ok(false)
    }

    fn lane_statement(&self, statement: &ast::Stmt) -> Checked<()> {
        match statement {
            ast::Stmt::Return { .. } => parallel_error(
                statement,
                "the arms of a parallel for run for every call of the batch, so they cannot return",
            ),
            ast::Stmt::For { parallel: true, .. } => parallel_error(
                statement,
                "a parallel for cannot be nested in another parallel for",
            ),
            _ => Ok(()),
        }
    }

    fn lane_refusal(&self, statements: &[Stmt]) -> Option<&'static str> {
        for statement in statements {
            let found = match statement {
                Stmt::Finish { .. } => Some("return"),
                Stmt::Parallel(_) => Some("run another parallel for"),
                Stmt::Take { .. } => Some("read events: read them before or after the batch"),
                Stmt::Effect { site, .. }
                    if self.sites[*site].kind == SiteKind::Dispatch
                        && !self.paid_sites.contains(site) =>
                {
                    Some("dispatch again")
                }
                Stmt::If {
                    then, otherwise, ..
                } => self
                    .lane_refusal(then)
                    .or_else(|| self.lane_refusal(otherwise)),
                Stmt::Match { arms, .. } => {
                    arms.iter().find_map(|arm| self.lane_refusal(&arm.body))
                }
                Stmt::Loop { body, .. } | Stmt::For { body, .. } => self.lane_refusal(body),
                _ => None,
            };
            if found.is_some() {
                return found;
            }
        }
        None
    }

    fn rewrite(
        &mut self,
        at: Position,
        list: &ast::Name,
        arms: &[ast::RewriteArm],
    ) -> Checked<Stmt> {
        let (field, element) = self.list_field(list, "rewrite")?;
        let variants = match element.variants(self.program) {
            Some(variants) if self.program.text_enum(&element).is_none() => variants,
            _ => {
                return error(
                    at,
                    format!(
                        "'rewrite {}' maps the entries of a list of a sum, found a list of {}",
                        list.text,
                        self.type_name(&element)
                    ),
                );
            }
        };
        let mut checked: Vec<Option<ir::RewriteArm>> = vec![None; variants.len()];
        for arm in arms {
            let index = self.arm_index(&element, &variants, &arm.pattern)?;
            let name = arm.pattern.name();
            if checked[index].is_some() {
                return error(
                    name.at,
                    format!("variant '{}' is rewritten twice", name.text),
                );
            }
            let fields = &variants[index].fields;
            let ast::Pattern::Variant {
                bindings: names, ..
            } = &arm.pattern
            else {
                unreachable!("arm_index admits only variant patterns on a sum");
            };
            if names.len() != fields.len() {
                return error(
                    name.at,
                    format!(
                        "variant '{}' has {} field(s), the pattern binds {}",
                        name.text,
                        fields.len(),
                        names.len()
                    ),
                );
            }
            let rewritten = self.scoped(|checker| {
                let mut bindings = Vec::new();
                for (binding, field) in names.iter().zip(fields) {
                    bindings.push(if binding.text == WILDCARD {
                        None
                    } else {
                        Some(checker.declare(binding, field.clone())?)
                    });
                }
                let entry = match &arm.entry {
                    None => ir::Rewritten::Dropped,
                    Some(value) => {
                        let value_at = value.at();
                        let mut effects = Vec::new();
                        let checked = checker.expr(value, Some(&element), &mut effects);
                        if !effects.is_empty() {
                            return error(
                                value_at,
                                "a rewrite arm runs no effect: it only maps an entry to another",
                            );
                        }
                        let (value, ty) = checked?;
                        checker.expect(value_at, &element, &ty)?;
                        ir::Rewritten::Into(value)
                    }
                };
                Ok(ir::RewriteArm {
                    variant: index,
                    bindings,
                    entry,
                })
            })?;
            checked[index] = Some(rewritten);
        }
        let arms = checked
            .into_iter()
            .enumerate()
            .map(|(variant, arm)| {
                arm.unwrap_or(ir::RewriteArm {
                    variant,
                    bindings: Vec::new(),
                    entry: ir::Rewritten::Kept,
                })
            })
            .collect();
        Ok(Stmt::Rewrite { field, arms })
    }

    fn match_statement(
        &mut self,
        at: Position,
        subject: &ast::Expr,
        arms: &[ast::Arm],
        out: &mut Vec<Stmt>,
    ) -> Checked<bool> {
        if let Some(handled) = self.hooked_match(at, subject, arms, out)? {
            return Ok(handled);
        }
        let subject_at = subject.at();
        let (subject, ty) = self.expr(subject, None, out)?;
        self.match_with(
            at,
            subject_at,
            (subject, ty),
            arms,
            &mut |checker, block| checker.block(block),
            None,
            out,
        )
    }

    #[allow(clippy::too_many_arguments, clippy::type_complexity)]
    fn match_with(
        &mut self,
        at: Position,
        subject_at: Position,
        (subject, ty): (Expr, Type),
        arms: &[ast::Arm],
        body: &mut dyn FnMut(&mut Self, &ast::Block) -> Checked<(Vec<Stmt>, bool)>,
        spawned: Option<hooks::Spawned>,
        out: &mut Vec<Stmt>,
    ) -> Checked<bool> {
        let Some(variants) = ty.variants(self.program) else {
            return error(
                subject_at,
                format!("'match' needs a sum type, found {}", self.type_name(&ty)),
            );
        };
        let text = self.program.text_enum(&ty).is_some();
        let mut checked: Vec<Option<(ir::Arm, bool)>> = vec![None; variants.len()];
        for arm in arms {
            let index = self.arm_index(&ty, &variants, &arm.pattern)?;
            let name = arm.pattern.name();
            if checked[index].is_some() {
                let shown = if text {
                    format!("value {}", quoted(&name.text))
                } else {
                    format!("variant '{}'", name.text)
                };
                return error(name.at, format!("{shown} is matched twice"));
            }
            let fields = &variants[index].fields;
            let empty = Vec::new();
            let names = match &arm.pattern {
                ast::Pattern::Variant { bindings, .. } => bindings,
                ast::Pattern::Value(_) => &empty,
            };
            if names.len() != fields.len() {
                return error(
                    name.at,
                    format!(
                        "variant '{}' has {} field(s), the pattern binds {}",
                        name.text,
                        fields.len(),
                        names.len()
                    ),
                );
            }
            let opens = spawned.filter(|_| index == ir::OK && matches!(ty, Type::Maybe(_)));
            let arm_checked = self.scoped(|checker| {
                let mut bindings = Vec::new();
                for (binding, field) in names.iter().zip(fields) {
                    bindings.push(if binding.text == WILDCARD {
                        opens.map(|_| checker.hidden("spawned", field.clone()))
                    } else {
                        Some(checker.declare(binding, field.clone())?)
                    });
                }
                let mut prelude = Vec::new();
                if let (Some(spawned), [Some(agent)]) = (opens, bindings.as_slice()) {
                    checker.spawned(spawned, *agent, arm.body.at, &mut prelude)?;
                }
                let (rest, returned) = body(checker, &arm.body)?;
                prelude.extend(rest);
                let body = prelude;
                Ok((
                    ir::Arm {
                        variant: index,
                        bindings,
                        body,
                    },
                    returned,
                ))
            })?;
            checked[index] = Some(arm_checked);
        }
        let missing: Vec<&str> = variants
            .iter()
            .zip(&checked)
            .filter(|(_, arm)| arm.is_none())
            .map(|(variant, _)| variant.name.as_str())
            .collect();
        if text && !missing.is_empty() {
            let listed: Vec<String> = missing.iter().map(|value| quoted(value)).collect();
            return error(
                at,
                format!(
                    "match on {} is missing {}",
                    self.type_name(&ty),
                    listed.join(", ")
                ),
            );
        }
        if missing.contains(&ir::OUTCOME_VARIANTS[ir::UNKNOWN]) && ty.reports_unknown(self.program)
        {
            return error(
                at,
                format!(
                    "match on {} is missing 'unknown': an external effect whose result was not recorded has an unknown outcome",
                    self.type_name(&ty)
                ),
            );
        }
        if !missing.is_empty() {
            let listed = missing
                .iter()
                .map(|name| format!("'{name}'"))
                .collect::<Vec<_>>()
                .join(", ");
            return error(
                at,
                format!("match on {} is missing {listed}", self.type_name(&ty)),
            );
        }
        let mut all_return = true;
        let mut out_arms = Vec::new();
        for arm in checked {
            let (arm, returned) = arm.expect("every variant has an arm once none is missing");
            all_return &= returned;
            out_arms.push(arm);
        }
        out.push(Stmt::Match {
            subject,
            ty,
            arms: out_arms,
        });
        Ok(all_return)
    }

    fn arm_index(
        &self,
        ty: &Type,
        variants: &[ir::Variant],
        pattern: &ast::Pattern,
    ) -> Checked<usize> {
        let name = pattern.name();
        let position = variants
            .iter()
            .position(|variant| variant.name == name.text);
        match (pattern, self.program.text_enum(ty).is_some(), position) {
            (ast::Pattern::Value(_), true, Some(index))
            | (ast::Pattern::Variant { .. }, false, Some(index)) => Ok(index),
            (ast::Pattern::Value(_), true, None) => error(
                name.at,
                format!(
                    "{} is not a value of {}",
                    quoted(&name.text),
                    self.type_name(ty)
                ),
            ),
            (ast::Pattern::Variant { .. }, false, None) => error(
                name.at,
                format!("'{}' is not a variant of {}", name.text, self.type_name(ty)),
            ),
            (ast::Pattern::Variant { .. }, true, _) => error(
                name.at,
                format!(
                    "{} is a text enum: match its values as text, such as {}",
                    self.type_name(ty),
                    quoted(&variants[0].name)
                ),
            ),
            (ast::Pattern::Value(_), false, _) => error(
                name.at,
                format!(
                    "a text pattern matches a text enum, not {}",
                    self.type_name(ty)
                ),
            ),
        }
    }

    fn site(
        &mut self,
        kind: SiteKind,
        class: SiteClass,
        result: Type,
        args: Vec<Expr>,
        out: &mut Vec<Stmt>,
    ) -> (Expr, Type) {
        let site = self.sites.len();
        self.sites.push(Site {
            kind,
            class,
            result: result.clone(),
            durability: Durability::of_site(kind, class),
            mode: None,
        });
        let local = self.temporary(site, result.clone());
        out.push(Stmt::Effect {
            site,
            args,
            result: local,
        });
        (Expr::Local(local), result)
    }

    fn dispatch_site(
        &mut self,
        result: Type,
        args: Vec<Expr>,
        out: &mut Vec<Stmt>,
    ) -> (Expr, Type) {
        if self.dispatch_pays() {
            return self.paid_site(
                SiteKind::Dispatch,
                SiteClass::Dispatched,
                result,
                args,
                paid::Paid::Dispatch,
                out,
            );
        }
        self.site(SiteKind::Dispatch, SiteClass::Dispatched, result, args, out)
    }

    fn listing_read(
        &mut self,
        at: Position,
        callee: &ast::Name,
        listing: ir::ListingId,
        args: &[ast::Expr],
        out: &mut Vec<Stmt>,
    ) -> Checked<(Expr, Type)> {
        let notified = match args {
            [] => None,
            [ast::Expr::Name(list)] => {
                let (field, element) = self.list_field(list, "append a notice to")?;
                let Some(notice) = self
                    .program
                    .notice
                    .filter(|_| element == Type::Sum(ir::ENTRY))
                else {
                    return error(
                        list.at,
                        format!(
                            "listing '{}' appends its notice to a list<entry, _>, and '{}' is not one",
                            callee.text, list.text
                        ),
                    );
                };
                Some((field, notice))
            }
            _ => {
                return error(
                    at,
                    format!(
                        "listing '{}' takes 0 argument(s), or the context to append its notice to, found {}",
                        callee.text,
                        args.len()
                    ),
                );
            }
        };
        let read = self.site(
            SiteKind::Listing(listing),
            SiteClass::Fixed(EffectClass::None),
            Type::Known(Box::new(Type::U64)),
            Vec::new(),
            out,
        );
        if let Some((field, notice)) = notified {
            let text = Expr::ListingNotice(listing);
            out.push(Stmt::If {
                condition: Expr::Binary {
                    op: BinaryOp::NotEqual,
                    operand: Type::Text,
                    left: Box::new(text.clone()),
                    right: Box::new(Expr::Text(String::new())),
                },
                then: vec![Stmt::Push {
                    field,
                    value: Expr::Construct {
                        ty: Type::Sum(ir::ENTRY),
                        variant: notice,
                        fields: vec![text],
                    },
                }],
                otherwise: Vec::new(),
            });
        }
        Ok(read)
    }

    fn settings(
        &mut self,
        callee: &ast::Name,
        given: Option<&ast::Settings>,
        out: &mut Vec<Stmt>,
    ) -> Checked<Vec<Expr>> {
        let declared = self
            .program
            .model
            .as_ref()
            .expect("a model name is bound only with a model")
            .settings
            .clone();
        let fields = given.map_or(&[][..], |given| given.fields.as_slice());
        if let (Some(given), true) = (given, declared.is_empty()) {
            return error(
                given.at,
                format!("model '{}' declares no settings", callee.text),
            );
        }
        for (index, (name, _)) in fields.iter().enumerate() {
            if !declared.iter().any(|setting| setting.name == name.text) {
                return error(
                    name.at,
                    format!(
                        "model '{}' declares no setting '{}'",
                        callee.text, name.text
                    ),
                );
            }
            if fields[..index]
                .iter()
                .any(|(earlier, _)| earlier.text == name.text)
            {
                return error(name.at, format!("setting '{}' is given twice", name.text));
            }
        }
        let mut values = Vec::with_capacity(declared.len());
        for setting in &declared {
            let Some((_, value)) = fields.iter().find(|(name, _)| name.text == setting.name) else {
                values.push(self.setting_default(setting));
                continue;
            };
            let at = value.at();
            let (value, ty) = self.expr(value, Some(&setting.ty), out)?;
            self.expect(at, &setting.ty, &ty)?;
            values.push(value);
        }
        Ok(values)
    }

    fn setting_default(&self, setting: &ir::Setting) -> Expr {
        match &setting.default {
            ir::Literal::Bool(value) => Expr::Bool(*value),
            ir::Literal::Text(value) if setting.ty == Type::Text => Expr::Text(value.clone()),
            ir::Literal::Text(value) => {
                let sum = self
                    .program
                    .text_enum(&setting.ty)
                    .expect("a text setting is a text enum");
                let variant = sum
                    .variants
                    .iter()
                    .position(|candidate| candidate.name == *value)
                    .expect("the checker took the default from the enum's values");
                Expr::Construct {
                    ty: setting.ty.clone(),
                    variant,
                    fields: Vec::new(),
                }
            }
            ir::Literal::U64(_) => panic!("a model setting is a bool or a text enum"),
        }
    }

    fn mode(&self, callee: &ast::Name, mode: &ast::Name) -> Checked<ir::ModeId> {
        let model = self
            .program
            .model
            .as_ref()
            .expect("a model name is bound only with a model");
        model
            .modes
            .iter()
            .position(|declared| *declared == mode.text)
            .ok_or_else(|| {
                crate::syntax::Diagnostic::new(
                    mode.at,
                    format!("model '{}' declares no mode '{}'", callee.text, mode.text),
                )
            })
    }

    fn wait(
        &mut self,
        at: Position,
        args: &[ast::Expr],
        hold: bool,
        out: &mut Vec<Stmt>,
    ) -> Checked<(Expr, Type)> {
        let builtin = if hold { "hold" } else { "wait" };
        let (duration, cap) = match args {
            [ast::Expr::Name(name)] => (None, name),
            [duration, ast::Expr::Name(cap)] => (Some(duration), cap),
            [other] => {
                return error(
                    other.at(),
                    format!(
                        "the duration of '{builtin}' must be a named constant in milliseconds, or bounded by one: {builtin}(duration) at most constant"
                    ),
                );
            }
            _ => {
                return error(
                    at,
                    format!("{builtin} takes 1 argument(s), found {}", args.len()),
                );
            }
        };
        let Some(&constant) = self.globals.constants.get(&cap.text) else {
            let what = if duration.is_some() {
                format!("the most a {builtin} sleeps")
            } else {
                format!("the duration of '{builtin}'")
            };
            return error(
                cap.at,
                format!(
                    "{what} must be a named constant in milliseconds: '{}' is not a constant",
                    cap.text
                ),
            );
        };
        let duration = match duration {
            None => Expr::Constant(constant),
            Some(duration) => {
                let duration_at = duration.at();
                let (value, ty) = self.expr(duration, Some(&Type::U64), out)?;
                self.expect(duration_at, &Type::U64, &ty)?;
                value
            }
        };
        let kind = if hold {
            SiteKind::Hold(constant)
        } else {
            SiteKind::Wait(constant)
        };
        Ok(self.site(
            kind,
            SiteClass::Fixed(EffectClass::None),
            Type::U64,
            vec![duration],
            out,
        ))
    }

    fn truncate(
        &mut self,
        at: Position,
        args: &[ast::Expr],
        out: &mut Vec<Stmt>,
    ) -> Checked<(Expr, Type)> {
        let [subject, tokens] = args else {
            return error(
                at,
                format!("truncate_middle takes 2 argument(s), found {}", args.len()),
            );
        };
        let constant = match tokens {
            ast::Expr::Name(name) => self.globals.constants.get(&name.text).copied(),
            _ => None,
        };
        let Some(constant) = constant else {
            return error(
                tokens.at(),
                "the tokens truncate_middle keeps must be a named constant",
            );
        };
        let units = ir::truncated_units_max(self.program.constants[constant].value);
        if units.is_none() {
            return error(
                tokens.at(),
                format!(
                    "truncate_middle keeps {} tokens, whose text bound passes u64",
                    self.program.constants[constant].value
                ),
            );
        }
        let subject_at = subject.at();
        let (value, ty) = self.expr(subject, Some(&Type::Text), out)?;
        self.expect(subject_at, &Type::Text, &ty)?;
        Ok((
            Expr::Truncate {
                text: Box::new(value),
                tokens: constant,
            },
            Type::Text,
        ))
    }

    fn context(&mut self, context: &ast::Expr, out: &mut Vec<Stmt>) -> Checked<(Expr, Type)> {
        let ast::Expr::With { list, entry, .. } = context else {
            return self.expr(context, None, out);
        };
        let (list, ty) = self.expr(list, None, out)?;
        let entry_type = Type::Sum(ir::ENTRY);
        let entry_at = entry.at();
        let (entry, found) = self.expr(entry, Some(&entry_type), out)?;
        self.expect(entry_at, &entry_type, &found)?;
        Ok((
            Expr::With {
                list: Box::new(list),
                entry: Box::new(entry),
            },
            ty,
        ))
    }

    fn args(
        &mut self,
        at: Position,
        what: &str,
        args: &[ast::Expr],
        wanted: &[Type],
        out: &mut Vec<Stmt>,
    ) -> Checked<Vec<Expr>> {
        if args.len() != wanted.len() {
            return error(
                at,
                format!(
                    "{what} takes {} argument(s), found {}",
                    wanted.len(),
                    args.len()
                ),
            );
        }
        let mut checked = Vec::new();
        for (arg, wanted) in args.iter().zip(wanted) {
            let (value, ty) = self.expr(arg, Some(wanted), out)?;
            self.expect(arg.at(), wanted, &ty)?;
            checked.push(value);
        }
        Ok(checked)
    }

    fn call(
        &mut self,
        callee: &ast::Name,
        args: &[ast::Expr],
        mode: Option<&ast::Name>,
        settings: Option<&ast::Settings>,
        expected: Option<&Type>,
        out: &mut Vec<Stmt>,
    ) -> Checked<(Expr, Type)> {
        if let Some(&function) = self.globals.functions.get(&callee.text) {
            return self.pure_call(callee, function, args, out);
        }
        self.refuse_impure(callee)?;
        if let Some(op) = ir::BytesOp::parse(&callee.text) {
            return self.bytes_builtin(callee.at, op, args, expected, out);
        }
        self.side_call(callee)?;
        let at = callee.at;
        let is_model = self.globals.model.as_deref() == Some(callee.text.as_str());
        if let Some(mode) = mode.filter(|_| !is_model) {
            return error(
                mode.at,
                format!(
                    "'mode {}' follows a call of '{}': only a model call takes a mode",
                    mode.text, callee.text
                ),
            );
        }
        if let Some(settings) = settings.filter(|_| !is_model) {
            return error(
                settings.at,
                format!(
                    "'with {{...}}' follows a call of '{}': only a model call takes settings",
                    callee.text
                ),
            );
        }
        if let Some(&tool_id) = self.globals.tools.get(&callee.text) {
            let tool = &self.program.tools[tool_id];
            if tool.attaches.is_some() {
                return error(
                    at,
                    format!(
                        "tool '{}' returns text or a blob: call it through dispatch, whose blob arm takes the blob",
                        callee.text
                    ),
                );
            }
            if tool.spawn.is_some() {
                self.plain_spawn(callee)?;
            }
            let mut wanted: Vec<Type> = tool.params.iter().map(|param| param.ty.clone()).collect();
            if tool.paid {
                wanted.pop();
            }
            let mut args = self.args(at, &format!("tool '{}'", callee.text), args, &wanted, out)?;
            let inner = Box::new(tool.returns.clone());
            if tool.paid {
                let payment = args.len();
                args.push(Expr::Text(String::new()));
                return Ok(self.paid_site(
                    SiteKind::Tool(tool_id),
                    SiteClass::Fixed(tool.effect),
                    Type::Maybe(inner),
                    args,
                    paid::Paid::Tool { payment },
                    out,
                ));
            }
            let result = if tool.effect.may_be_unknown() {
                Type::Maybe(inner)
            } else {
                Type::Known(inner)
            };
            return Ok(self.site(
                SiteKind::Tool(tool_id),
                SiteClass::Fixed(tool.effect),
                result,
                args,
                out,
            ));
        }
        if let Some(&code) = self.globals.codes.get(&callee.text) {
            let args = self.args(
                at,
                &format!("code tool '{}'", callee.text),
                args,
                &[Type::Text],
                out,
            )?;
            return Ok(self.site(
                SiteKind::Cell(code),
                SiteClass::Cell,
                Type::Maybe(Box::new(Type::Text)),
                args,
                out,
            ));
        }
        if let Some(&listing) = self.globals.listings.get(&callee.text) {
            return self.listing_read(at, callee, listing, args, out);
        }
        if self.globals.model.as_deref() == Some(callee.text.as_str()) {
            let [context] = args else {
                return error(
                    at,
                    format!(
                        "model '{}' takes the context list as its one argument",
                        callee.text
                    ),
                );
            };
            let context_at = context.at();
            let (value, ty) = self.context(context, out)?;
            let is_context =
                matches!(&ty, Type::List { element, .. } if **element == Type::Sum(ir::ENTRY));
            if !is_context {
                return error(
                    context_at,
                    format!(
                        "model '{}' reads a list<entry, _>, found {}",
                        callee.text,
                        self.type_name(&ty)
                    ),
                );
            }
            let result = self
                .program
                .model
                .as_ref()
                .expect("a model name is bound only with a model")
                .result();
            let mode = mode.map(|mode| self.mode(callee, mode)).transpose()?;
            let mut args = vec![value];
            args.extend(self.settings(callee, settings, out)?);
            let called = self.site(
                SiteKind::Model,
                SiteClass::Fixed(EffectClass::Idempotent),
                result,
                args,
                out,
            );
            self.sites
                .last_mut()
                .expect("a model call just added its site")
                .mode = mode;
            return Ok(called);
        }
        if let Some(op) = ir::TextOp::parse(&callee.text) {
            let wanted = vec![Type::Text; op.arity()];
            let args = self.args(at, op.name(), args, &wanted, out)?;
            return Ok((Expr::TextBuiltin { op, args }, op.result()));
        }
        match callee.text.as_str() {
            "len" => {
                let [list] = args else {
                    return error(at, "len takes one list or text");
                };
                let list_at = list.at();
                let (value, ty) = self.borrowed(list, out)?;
                match ty {
                    Type::List { .. } | Type::Bytes(_) => {
                        Ok((Expr::Len(Box::new(value)), Type::U64))
                    }
                    Type::Text => Ok((Expr::TextLen(Box::new(value)), Type::U64)),
                    _ => error(
                        list_at,
                        format!("len takes a list or text, found {}", self.type_name(&ty)),
                    ),
                }
            }
            "truncate_middle" => self.truncate(at, args, out),
            ir::SPENT_BUILTIN if self.program.wallet.is_some() => {
                self.args(at, ir::SPENT_BUILTIN, args, &[], out)?;
                Ok((Expr::Field(self.globals.fields[ir::SPENT_FIELD]), Type::U64))
            }
            "dispatch" => {
                self.plain_dispatch(at)?;
                let args = self.args(at, "dispatch", args, &[Type::Sum(ir::CALL)], out)?;
                let result = self.program.dispatch_result();
                Ok(self.dispatch_site(result, args, out))
            }
            "wait" => self.wait(at, args, false, out),
            "hold" => {
                if self.program.events.jobs.is_none() {
                    return error(
                        at,
                        format!(
                            "'hold' waits for job notices, so it needs 'on {EVENT_JOB}({JOB_PARAMETER}: text) bound N' on the harness"
                        ),
                    );
                }
                self.events_readable(at, "hold")?;
                self.wait(at, args, true, out)
            }
            JOIN => self.join(at, args, out),
            DENY | ALLOW | RESPOND => error(
                at,
                format!(
                    "'{}' is a statement of a 'before tool' or 'after tool' block, not a value",
                    callee.text
                ),
            ),
            "suspend" => {
                if !self.program.events.resume {
                    return error(
                        at,
                        format!("'suspend' needs 'on {EVENT_RESUME}' on the harness"),
                    );
                }
                let args = self.args(at, "suspend", args, &[Type::Text], out)?;
                Ok(self.site(
                    SiteKind::Suspend,
                    SiteClass::Fixed(EffectClass::None),
                    Type::Text,
                    args,
                    out,
                ))
            }
            "now" | "random" => {
                self.args(at, &callee.text, args, &[], out)?;
                let kind = if callee.text == "now" {
                    SiteKind::Now
                } else {
                    SiteKind::Random
                };
                Ok(self.site(
                    kind,
                    SiteClass::Fixed(EffectClass::None),
                    Type::U64,
                    Vec::new(),
                    out,
                ))
            }
            _ => {
                if let Some((code, _)) = self.program.waits(&callee.text) {
                    return error(
                        at,
                        format!(
                            "wait tool '{}' of code '{}' is called by the model, through dispatch: a handler cannot call it",
                            callee.text, self.program.codes[code].name
                        ),
                    );
                }
                self.construct(callee, args, expected, out)
            }
        }
    }

    fn variant_of(
        &self,
        name: &ast::Name,
        expected: Option<&Type>,
    ) -> Checked<(Type, ir::VariantId, Vec<Type>)> {
        if let Some(expected) = expected
            && self.program.text_enum(expected).is_none()
            && let Some(variants) = expected.variants(self.program)
            && let Some(index) = variants
                .iter()
                .position(|variant| variant.name == name.text)
        {
            return Ok((expected.clone(), index, variants[index].fields.clone()));
        }
        let usable = |sum: usize| {
            let sum = &self.program.sums[sum];
            sum.kind == ir::SumKind::Tagged && !sum.variants.is_empty()
        };
        let mut candidates = Vec::new();
        for (sum_id, sum) in self
            .program
            .sums
            .iter()
            .enumerate()
            .filter(|(id, _)| usable(*id))
        {
            if let Some(index) = sum
                .variants
                .iter()
                .position(|variant| variant.name == name.text)
            {
                candidates.push((Type::Sum(sum_id), index, sum.variants[index].fields.clone()));
            }
        }
        let generic = ir::OUTCOME_VARIANTS.contains(&name.text.as_str());
        match (candidates.len(), generic) {
            (1, false) => Ok(candidates.remove(0)),
            (0, false) => error(name.at, format!("unknown name '{}'", name.text)),
            _ => {
                let mut owners: Vec<String> = candidates
                    .iter()
                    .map(|(ty, ..)| self.type_name(ty))
                    .collect();
                if generic {
                    owners.push("known<T>".to_owned());
                    owners.push("maybe<T>".to_owned());
                }
                error(
                    name.at,
                    format!(
                        "cannot tell which type '{}' builds here: it is a variant of {}",
                        name.text,
                        owners.join(", ")
                    ),
                )
            }
        }
    }

    fn construct(
        &mut self,
        name: &ast::Name,
        args: &[ast::Expr],
        expected: Option<&Type>,
        out: &mut Vec<Stmt>,
    ) -> Checked<(Expr, Type)> {
        let (ty, variant, fields) = self.variant_of(name, expected)?;
        let fields = self.args(
            name.at,
            &format!("variant '{}'", name.text),
            args,
            &fields,
            out,
        )?;
        Ok((
            Expr::Construct {
                ty: ty.clone(),
                variant,
                fields,
            },
            ty,
        ))
    }

    fn expr(
        &mut self,
        expr: &ast::Expr,
        expected: Option<&Type>,
        out: &mut Vec<Stmt>,
    ) -> Checked<(Expr, Type)> {
        match expr {
            ast::Expr::Number(value, _) => Ok((Expr::U64(*value), Type::U64)),
            ast::Expr::Text(text, at) => self.text(text, *at, expected),
            ast::Expr::Bool(value, _) => Ok((Expr::Bool(*value), Type::Bool)),
            ast::Expr::Name(name) => self.name(name, expected, out),
            ast::Expr::Index { at, base, index } => self.index(*at, base, index, out),
            ast::Expr::Empty(at) => self.empty(*at, expected),
            ast::Expr::Member { base, field } => {
                let (base, ty) = self.expr(base, None, out)?;
                let index = ir::CALL_FIELDS.iter().position(|name| *name == field.text);
                match (&ty, index) {
                    (Type::Sum(ir::CALL), Some(index)) => Ok((
                        Expr::Member {
                            base: Box::new(base),
                            index,
                        },
                        Type::Text,
                    )),
                    _ => error(
                        field.at,
                        format!("{} has no field '{}'", self.type_name(&ty), field.text),
                    ),
                }
            }
            ast::Expr::Call {
                callee,
                args,
                mode,
                settings,
            } => self.call(
                callee,
                args,
                mode.as_ref(),
                settings.as_ref(),
                expected,
                out,
            ),
            ast::Expr::Binary {
                at,
                op,
                left,
                right,
            } => self.binary(*at, *op, left, right, out),
            ast::Expr::Not { operand, .. } => {
                let operand_at = operand.at();
                let (operand, ty) = self.expr(operand, Some(&Type::Bool), out)?;
                self.expect(operand_at, &Type::Bool, &ty)?;
                Ok((Expr::Not(Box::new(operand)), Type::Bool))
            }
            ast::Expr::Take { at, events } => self.take(*at, events, out),
            ast::Expr::With { at, .. } => error(
                *at,
                "'with' adds an entry to the context a model call reads: it is only a model call's argument",
            ),
        }
    }

    fn text(&self, text: &str, at: Position, expected: Option<&Type>) -> Checked<(Expr, Type)> {
        let Some(sum) = expected.and_then(|expected| self.program.text_enum(expected)) else {
            return Ok((Expr::Text(text.to_owned()), Type::Text));
        };
        let ty = expected.expect("a text enum is expected").clone();
        let Some(variant) = sum.variants.iter().position(|value| value.name == text) else {
            return error(
                at,
                format!("{} is not a value of {}", quoted(text), sum.name),
            );
        };
        Ok((
            Expr::Construct {
                ty: ty.clone(),
                variant,
                fields: Vec::new(),
            },
            ty,
        ))
    }

    fn name(
        &mut self,
        name: &ast::Name,
        expected: Option<&Type>,
        out: &mut Vec<Stmt>,
    ) -> Checked<(Expr, Type)> {
        if let Some(local) = self.lookup(&name.text) {
            return Ok(self.local_read(local));
        }
        if let Some(function) = &self.pure
            && (self.globals.fields.contains_key(&name.text)
                || (self.program.events.cancel && name.text == CANCELLED_READ))
        {
            return error(
                name.at,
                format!(
                    "fn '{function}' is pure: it cannot read '{}', since it reads no state or events",
                    name.text
                ),
            );
        }
        if self.program.events.cancel && name.text == CANCELLED_READ {
            self.events_readable(name.at, CANCELLED_READ)?;
            return Ok((Expr::Cancelled, Type::Bool));
        }
        if let Some(&field) = self.globals.fields.get(&name.text) {
            return Ok((Expr::Field(field), self.program.state[field].ty.clone()));
        }
        if let Some(&constant) = self.globals.constants.get(&name.text) {
            return Ok((Expr::Constant(constant), Type::U64));
        }
        if self.globals.effect(&name.text) {
            return error(
                name.at,
                format!("'{}' is an effect: call it with arguments", name.text),
            );
        }
        self.construct(name, &[], expected, out)
    }

    fn binary(
        &mut self,
        at: Position,
        op: BinaryOp,
        left: &ast::Expr,
        right: &ast::Expr,
        out: &mut Vec<Stmt>,
    ) -> Checked<(Expr, Type)> {
        let (operand, result) = match op {
            BinaryOp::Add | BinaryOp::Subtract | BinaryOp::Multiply => (Some(Type::U64), Type::U64),
            BinaryOp::Divide | BinaryOp::Remainder => {
                self.pure_only(at, &format!("'{}'", op.symbol()))?;
                (Some(Type::U64), Type::U64)
            }
            BinaryOp::Concat => (Some(Type::Text), Type::Text),
            BinaryOp::Less | BinaryOp::LessEqual | BinaryOp::Greater | BinaryOp::GreaterEqual => {
                (Some(Type::U64), Type::Bool)
            }
            BinaryOp::And | BinaryOp::Or => (Some(Type::Bool), Type::Bool),
            BinaryOp::Equal | BinaryOp::NotEqual => (None, Type::Bool),
        };
        let left_at = left.at();
        let right_at = right.at();
        let (left, left_type) = self.expr(left, operand.as_ref(), out)?;
        if operand.is_none() && !matches!(left_type, Type::U64 | Type::Bool | Type::Text) {
            return error(
                at,
                format!(
                    "'{}' compares u64, bool or text, not {}",
                    op.symbol(),
                    self.type_name(&left_type)
                ),
            );
        }
        let (right, right_type) =
            self.expr(right, Some(operand.as_ref().unwrap_or(&left_type)), out)?;
        let operand = match operand {
            Some(wanted) => {
                self.expect(left_at, &wanted, &left_type)?;
                self.expect(right_at, &wanted, &right_type)?;
                wanted
            }
            None => {
                self.expect(right_at, &left_type, &right_type)?;
                left_type
            }
        };
        Ok((
            Expr::Binary {
                op,
                operand,
                left: Box::new(left),
                right: Box::new(right),
            },
            result,
        ))
    }
}

fn parallel_body<'b>(
    at: Position,
    name: &ast::Name,
    body: &'b ast::Block,
) -> Checked<(Position, &'b ast::Expr, &'b [ast::Arm])> {
    let shape = "the body of a parallel for is only a match on dispatch";
    let Some(first) = body.statements.first() else {
        return error(at, format!("{shape}({}): found nothing", name.text));
    };
    let ast::Stmt::Match {
        at: match_at,
        subject,
        arms,
    } = first
    else {
        return parallel_error(first, &format!("{shape}({})", name.text));
    };
    let dispatches_item = matches!(
        subject,
        ast::Expr::Call { callee, args, mode: None, settings: None }
            if callee.text == "dispatch"
                && matches!(args.as_slice(), [ast::Expr::Name(item)] if item.text == name.text)
    );
    if !dispatches_item {
        return error(
            subject.at(),
            format!(
                "a parallel for matches on dispatch({}), the item it walks",
                name.text
            ),
        );
    }
    if let Some(extra) = body.statements.get(1) {
        return parallel_error(extra, &format!("{shape}({})", name.text));
    }
    Ok((*match_at, subject, arms))
}

fn parallel_error<T>(statement: &ast::Stmt, shape: &str) -> Checked<T> {
    let at = statement_at(statement);
    let found = match statement {
        ast::Stmt::For { parallel: true, .. } => {
            return error(
                at,
                "a parallel for cannot be nested in another parallel for",
            );
        }
        ast::Stmt::Let { .. } | ast::Stmt::Var { .. } => "a let".to_owned(),
        ast::Stmt::SetIndex { .. } => "a set".to_owned(),
        ast::Stmt::Assign { .. } => "an assignment".to_owned(),
        ast::Stmt::Push { .. } => "a push".to_owned(),
        ast::Stmt::Clear { .. } => "a clear".to_owned(),
        ast::Stmt::Keep { .. } | ast::Stmt::KeepBlobs { .. } => "a keep".to_owned(),
        ast::Stmt::Rewrite { .. } => "a rewrite".to_owned(),
        ast::Stmt::If { .. } => "an if".to_owned(),
        ast::Stmt::Match { .. } => "a match".to_owned(),
        ast::Stmt::Loop { .. } => "a loop".to_owned(),
        ast::Stmt::For { .. } => "a for loop".to_owned(),
        ast::Stmt::Return { .. } => "a return".to_owned(),
        ast::Stmt::Call { callee, .. }
        | ast::Stmt::Inlined {
            function: callee, ..
        } => format!("a call of fn '{}'", callee.text),
        ast::Stmt::Climb(_) | ast::Stmt::Yield { .. } => {
            panic!("climbs are expanded before handlers are lowered")
        }
    };
    error(at, format!("{shape}: found {found}"))
}

pub(super) fn statement_at(statement: &ast::Stmt) -> Position {
    match statement {
        ast::Stmt::Let { name, .. }
        | ast::Stmt::Assign { name, .. }
        | ast::Stmt::Var { name, .. } => name.at,
        ast::Stmt::SetIndex { at, .. } => *at,
        ast::Stmt::Call { callee, .. } => callee.at,
        ast::Stmt::Inlined { at, .. } | ast::Stmt::Yield { at, .. } => *at,
        ast::Stmt::Climb(climb) => climb.at,
        ast::Stmt::Push { at, .. }
        | ast::Stmt::Clear { at, .. }
        | ast::Stmt::Keep { at, .. }
        | ast::Stmt::KeepBlobs { at, .. }
        | ast::Stmt::Rewrite { at, .. }
        | ast::Stmt::If { at, .. }
        | ast::Stmt::Match { at, .. }
        | ast::Stmt::Loop { at, .. }
        | ast::Stmt::For { at, .. }
        | ast::Stmt::Return { at, .. } => *at,
    }
}
