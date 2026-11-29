use std::fs;
use std::process::ExitCode;

#[path = "../src/emit/wasm/encode.rs"]
mod encode;
#[path = "../src/emit/wasm/flat.rs"]
mod flat;
#[path = "../src/emit/wasm/shake.rs"]
mod shake;

mod assemble {
    include!("../src/emit/wasm/assemble.rs");

    const BODY_SOURCE_BYTES_MAX: usize = 4194304;

    fn projection_headers(
        forms: &[Sexp],
    ) -> Result<(Names, Module, Vec<(Header, &[Sexp], u32)>), String> {
        for form in forms {
            if !matches!(form.head(), Some("func" | "import")) {
                let line = match form {
                    Sexp::List(items, opened) => {
                        items.first().map(Sexp::line).unwrap_or(*opened)
                    }
                    _ => form.line(),
                };
                return fail(line, "body unsupported: module environment form");
            }
        }
        let mut module = Module::default();
        let mut names = Names {
            functions: BTreeMap::new(),
            globals: BTreeMap::new(),
            symbols: BTreeMap::new(),
        };
        for form in forms {
            if form.head() == Some("import") {
                import(form, &mut module, &mut names)?;
            }
        }
        let imported = index_u32(module.imports.len());
        let mut bodies = Vec::new();
        for form in forms {
            if form.head() != Some("func") {
                continue;
            }
            let Sexp::List(items, line) = form else {
                unreachable!()
            };
            let parsed = header(items, *line)?;
            let index = imported + index_u32(bodies.len());
            let name = parsed.name.clone().expect("a header is named");
            let ty = module.type_index(FuncType {
                params: parsed.params.iter().map(|(_, ty)| *ty).collect(),
                results: parsed.results.clone(),
            });
            if names.functions.insert(name, index).is_some() {
                return fail(*line, "a function is named twice");
            }
            if let Some(export) = &parsed.export {
                module.exports.push(Export {
                    name: export.clone(),
                    kind: ExportKind::Function,
                    index,
                });
            }
            bodies.push((parsed, items.as_slice(), ty));
        }
        Ok((names, module, bodies))
    }

    pub fn body_projection(
        source: &str,
        selected: &str,
        with_flat: bool,
    ) -> Result<(Vec<u8>, Option<Vec<u8>>), String> {
        if source.len() > BODY_SOURCE_BYTES_MAX {
            return Err("body bound: source_bytes_max".to_owned());
        }
        let forms = tokenize(source)?;
        let (names, mut module, bodies) = projection_headers(&forms)?;
        let mut selected_body = None;
        for (parsed, items, ty) in bodies {
            let is_selected = parsed.name.as_deref() == Some(selected);
            if !is_selected && !with_flat {
                continue;
            }
            let compiled = function(&names, &parsed, items, ty)?;
            if is_selected {
                let mut body = compiled.body.clone();
                assert_eq!(body.pop(), Some(OP_END));
                selected_body = Some(body);
            }
            if with_flat {
                module.functions.push(compiled);
            }
        }
        let body = selected_body
            .ok_or_else(|| "body invalid: selected function not found".to_owned())?;
        let flat = with_flat.then(|| super::flat::flatten(&module));
        Ok((body, flat))
    }
}

fn run() -> Result<(), String> {
    let arguments: Vec<String> = std::env::args().collect();
    let (input, body_path, flat_path, selected) = match arguments.as_slice() {
        [_, input, body] => (input, body, None, "$f"),
        [_, input, body, flat] => (input, body, Some(flat), "$f"),
        [_, input, body, flat, selected] => (input, body, Some(flat), selected.as_str()),
        _ => {
            return Err(
                "usage: bootstrap-assemble-body-oracle SOURCE BODY [FLAT [SELECTED]]".to_owned(),
            );
        }
    };
    let source = fs::read_to_string(input).map_err(|error| error.to_string())?;
    let (body, flat) = assemble::body_projection(&source, selected, flat_path.is_some())?;
    fs::write(body_path, body).map_err(|error| error.to_string())?;
    if let Some(path) = flat_path {
        fs::write(path, flat.expect("flat requested")).map_err(|error| error.to_string())?;
    }
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}
