use std::collections::BTreeSet;
use std::fmt::Write;

use harnesslang::ir::{BinaryOp, BytesOp, Expr, Handler, Program, Stmt, Type};

fn native_type(ty: &Type) -> Result<&'static str, String> {
    match ty {
        Type::U64 => Ok("u64"),
        Type::Bool => Ok("bool"),
        Type::Bytes(_) => Ok("Bytes"),
        _ => Err(format!("unsupported native type {ty:?}")),
    }
}

struct Emitter<'a> {
    program: &'a Program,
    pending: BTreeSet<usize>,
    borrow_reads: bool,
    borrowed: BTreeSet<usize>,
}

impl Emitter<'_> {
    fn expression(&mut self, expression: &Expr) -> Result<String, String> {
        Ok(match expression {
            Expr::U64(value) => format!("{value}u64"),
            Expr::Bool(value) => value.to_string(),
            Expr::Constant(id) => format!("{}u64", self.program.constants[*id].value),
            Expr::Local(id) if self.borrowed.contains(id) => format!("Rc::clone(l{id})"),
            Expr::Local(id) => format!("l{id}.clone()"),
            Expr::Not(value) => format!("(!{})", self.expression(value)?),
            Expr::Len(value) if self.borrow_reads => {
                format!("(({}).len() as u64)", self.borrow(value)?)
            }
            Expr::Len(value) => format!("({}.len() as u64)", self.expression(value)?),
            Expr::Binary {
                op,
                operand,
                left,
                right,
            } => {
                if !matches!(operand, Type::U64 | Type::Bool) {
                    return Err("native binary operands must be u64 or bool".to_owned());
                }
                self.binary(*op, left, right)?
            }
            Expr::Call { function, args } => {
                self.pending.insert(*function);
                let definition = self
                    .program
                    .functions
                    .get(*function)
                    .ok_or("invalid native call")?;
                if args.len() != definition.params.len() {
                    return Err("invalid native call arity".to_owned());
                }
                let args = args
                    .iter()
                    .zip(&definition.params)
                    .map(|(arg, param)| {
                        if self.borrow_reads
                            && matches!(definition.locals[*param].ty, Type::Bytes(_))
                        {
                            self.borrow(arg)
                        } else {
                            self.expression(arg)
                        }
                    })
                    .collect::<Result<Vec<_>, _>>()?;
                format!("f{function}({})?", args.join(","))
            }
            Expr::Bytes { op, args } => self.bytes(*op, args)?,
            Expr::Index { base, index } if self.borrow_reads => format!(
                "byte_get({}, {})?",
                self.borrow(base)?,
                self.expression(index)?
            ),
            Expr::Index { base, index } => format!(
                "byte_get(&{}, {})?",
                self.expression(base)?,
                self.expression(index)?
            ),
            Expr::Copy { value, bytes: true } if self.borrow_reads => {
                format!("byte_copy({})?", self.borrow(value)?)
            }
            Expr::Copy { value, bytes: true } => {
                format!("byte_copy(&{})?", self.expression(value)?)
            }
            _ => {
                return Err(format!(
                    "unsupported reachable native expression {expression:?}"
                ));
            }
        })
    }

    fn borrow(&mut self, expression: &Expr) -> Result<String, String> {
        match expression {
            Expr::Local(id) if self.borrowed.contains(id) => Ok(format!("l{id}")),
            Expr::Local(id) => Ok(format!("&l{id}")),
            _ => Ok(format!("&({})", self.expression(expression)?)),
        }
    }

    fn binary(&mut self, op: BinaryOp, left: &Expr, right: &Expr) -> Result<String, String> {
        let left = self.expression(left)?;
        let right = self.expression(right)?;
        let arithmetic = match op {
            BinaryOp::Add => Some(("checked_add", "u64 overflow in '+'")),
            BinaryOp::Subtract => Some(("checked_sub", "u64 underflow in '-'")),
            BinaryOp::Multiply => Some(("checked_mul", "u64 overflow in '*'")),
            BinaryOp::Divide => Some(("checked_div", "u64 division by zero in '/'")),
            BinaryOp::Remainder => Some(("checked_rem", "u64 division by zero in '%'")),
            _ => None,
        };
        if let Some((method, trap)) = arithmetic {
            return Ok(format!(
                "({left}).{method}({right}).ok_or(Trap::Arithmetic({trap:?}))?"
            ));
        }
        let operator = match op {
            BinaryOp::Equal => "==",
            BinaryOp::NotEqual => "!=",
            BinaryOp::Less => "<",
            BinaryOp::LessEqual => "<=",
            BinaryOp::Greater => ">",
            BinaryOp::GreaterEqual => ">=",
            BinaryOp::And => "&",
            BinaryOp::Or => "|",
            _ => return Err("unsupported native binary operator".to_owned()),
        };
        Ok(format!("({left} {operator} {right})"))
    }

    fn bytes(&mut self, op: BytesOp, args: &[Expr]) -> Result<String, String> {
        if args.len() != op.arity() {
            return Err("invalid bytes builtin arity".to_owned());
        }
        if self.borrow_reads {
            match op {
                BytesOp::Get => {
                    return Ok(format!(
                        "byte_get({}, {})?",
                        self.borrow(&args[0])?,
                        self.expression(&args[1])?
                    ));
                }
                BytesOp::Slice => {
                    return Ok(format!(
                        "byte_slice({}, {}, {})?",
                        self.borrow(&args[0])?,
                        self.expression(&args[1])?,
                        self.expression(&args[2])?
                    ));
                }
                _ => (),
            }
        }
        let args = args
            .iter()
            .map(|arg| self.expression(arg))
            .collect::<Result<Vec<_>, _>>()?;
        match op {
            BytesOp::Empty => Ok("Bytes::default()".to_owned()),
            BytesOp::Get => Ok(format!("byte_get(&{}, {})?", args[0], args[1])),
            BytesOp::Slice => Ok(format!(
                "byte_slice(&{}, {}, {})?",
                args[0], args[1], args[2]
            )),
            _ => Err(format!("unsupported reachable bytes builtin {op:?}")),
        }
    }

    fn block(
        &mut self,
        function: &Handler,
        statements: &[Stmt],
        out: &mut String,
    ) -> Result<(), String> {
        for statement in statements {
            match statement {
                Stmt::Let { local, .. }
                | Stmt::Set { local, .. }
                | Stmt::PushLocal { local, .. }
                | Stmt::SetIndex { local, .. }
                    if self.borrowed.contains(local) =>
                {
                    return Err(format!(
                        "borrow-reads rejects mutated byte parameter {local} in {}",
                        function.name
                    ));
                }
                _ => (),
            }
            match statement {
                Stmt::Let { local, value } | Stmt::Set { local, value } => {
                    writeln!(out, "l{local} = {};", self.expression(value)?).unwrap();
                }
                Stmt::If {
                    condition,
                    then,
                    otherwise,
                } => {
                    writeln!(out, "if {} {{", self.expression(condition)?).unwrap();
                    self.block(function, then, out)?;
                    out.push_str("} else {\n");
                    self.block(function, otherwise, out)?;
                    out.push_str("}\n");
                }
                Stmt::While {
                    index,
                    bound,
                    condition,
                    body,
                } => {
                    writeln!(
                        out,
                        "for iteration_{index} in 0..{}u64 {{\nl{index} = iteration_{index};",
                        bound.value
                    )
                    .unwrap();
                    writeln!(out, "if !({}) {{ break; }}", self.expression(condition)?).unwrap();
                    self.block(function, body, out)?;
                    out.push_str("}\n");
                }
                Stmt::Loop { index, bound, body } => {
                    writeln!(
                        out,
                        "for iteration_{index} in 0..{}u64 {{\nl{index} = iteration_{index};",
                        bound.value
                    )
                    .unwrap();
                    self.block(function, body, out)?;
                    out.push_str("}\n");
                }
                Stmt::PushLocal {
                    local,
                    value,
                    append,
                } => {
                    let Type::Bytes(capacity) = &function.locals[*local].ty else {
                        return Err("native push requires bytes".to_owned());
                    };
                    writeln!(out, "{{ let value = {};", self.expression(value)?).unwrap();
                    writeln!(
                        out,
                        "{}(&mut l{local}, {}value, {}, {:?})?; }}",
                        if *append { "byte_append" } else { "byte_push" },
                        if *append { "&" } else { "" },
                        capacity.value,
                        capacity.name
                    )
                    .unwrap();
                }
                Stmt::Finish { value } => {
                    writeln!(out, "return Ok({});", self.expression(value)?).unwrap();
                }
                _ => {
                    return Err(format!(
                        "unsupported reachable native statement {statement:?}"
                    ));
                }
            }
        }
        Ok(())
    }

    fn function(&mut self, id: usize) -> Result<String, String> {
        let function = self
            .program
            .functions
            .get(id)
            .ok_or("invalid native function id")?;
        if function.requires.is_some() || !function.sites.is_empty() {
            return Err("native pure functions cannot have requirements or effects".to_owned());
        }
        self.borrowed = if self.borrow_reads {
            function
                .params
                .iter()
                .copied()
                .filter(|param| matches!(function.locals[*param].ty, Type::Bytes(_)))
                .collect()
        } else {
            BTreeSet::new()
        };
        let mut out = format!("fn f{id}(");
        for param in &function.params {
            write!(
                out,
                "mut l{param}: {}{},",
                if self.borrowed.contains(param) {
                    "&"
                } else {
                    ""
                },
                native_type(&function.locals[*param].ty)?
            )
            .unwrap();
        }
        writeln!(
            out,
            ") -> Result<{}, Trap> {{",
            native_type(&function.returns)?
        )
        .unwrap();
        for (local, field) in function.locals.iter().enumerate() {
            if !function.params.contains(&local) {
                writeln!(
                    out,
                    "let mut l{local}: {} = Default::default();",
                    native_type(&field.ty)?
                )
                .unwrap();
            }
        }
        self.block(function, &function.body, &mut out)?;
        out.push_str("unreachable!(\"checked function returns\")\n}\n");
        Ok(out)
    }
}

fn generate(program: &Program, borrow_reads: bool) -> Result<String, String> {
    let entry = program
        .functions
        .iter()
        .position(|function| function.name == "encode_bytes")
        .ok_or("encoder has no encode_bytes pure function")?;
    let function = &program.functions[entry];
    let [param] = function.params.as_slice() else {
        return Err("encode_bytes requires one parameter".to_owned());
    };
    let (Type::Bytes(input), Type::Bytes(output)) =
        (&function.locals[*param].ty, &function.returns)
    else {
        return Err("encode_bytes must take and return bounded bytes".to_owned());
    };
    if input.value > u64::from(u32::MAX) || output.value > u64::from(u32::MAX) {
        return Err("encoder byte bounds must fit u32".to_owned());
    }
    let mut emitter = Emitter {
        program,
        pending: BTreeSet::from([entry]),
        borrow_reads,
        borrowed: BTreeSet::new(),
    };
    let mut done = BTreeSet::new();
    let mut out = String::from(
        "#![allow(unused_mut, unused_assignments, unused_parens, unreachable_code, clippy::clone_on_copy)]\n",
    );
    out.push_str(include_str!("../runtime.rs"));
    while let Some(id) = emitter.pending.pop_first() {
        if !done.insert(id) {
            continue;
        }
        if done.len() > program.functions.len() {
            return Err("invalid native call graph".to_owned());
        }
        out.push_str(&emitter.function(id)?);
    }
    writeln!(out, "const INPUT_BYTES_MAX: u64 = {};", input.value).unwrap();
    writeln!(out, "const OUTPUT_BYTES_MAX: u64 = {};", output.value).unwrap();
    writeln!(
        out,
        "fn encode_raw(input: Bytes) -> Result<Bytes, Trap> {{ f{entry}({}input) }}",
        if borrow_reads { "&" } else { "" }
    )
    .unwrap();
    out.push_str(include_str!("../driver.rs"));
    Ok(out)
}

fn main() -> Result<(), String> {
    let arguments: Vec<String> = std::env::args().collect();
    let (source, output, borrow_reads) = match arguments.as_slice() {
        [_, source, output] => (source, output, false),
        [_, source, output, option] if option == "--borrow-reads" => (source, output, true),
        _ => return Err("usage: encoder-aot <encoder.hl> <output.rs> [--borrow-reads]".to_owned()),
    };
    let program = harnesslang::load::load(source)?;
    let source = generate(&program, borrow_reads)?;
    std::fs::write(output, source).map_err(|error| error.to_string())
}
