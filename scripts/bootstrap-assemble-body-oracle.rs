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

    fn projection_forms(source: &str) -> Result<Vec<Sexp>, String> {
        if source.len() > BODY_SOURCE_BYTES_MAX {
            return Err("body bound: source_bytes_max".to_owned());
        }
        tokenize(source)
    }

    pub fn body_projection(source: &str, selected: &str) -> Result<Vec<u8>, String> {
        let forms = projection_forms(source)?;
        let (names, _, bodies) = projection_headers(&forms)?;
        for (parsed, items, ty) in bodies {
            if parsed.name.as_deref() == Some(selected) {
                let mut body = function(&names, &parsed, items, ty)?.body;
                assert_eq!(body.pop(), Some(OP_END));
                return Ok(body);
            }
        }
        Err("body invalid: selected function not found".to_owned())
    }

    pub fn module_flat_projection(source: &str) -> Result<Vec<u8>, String> {
        let forms = projection_forms(source)?;
        let (names, mut module, bodies) = projection_headers(&forms)?;
        for (parsed, items, ty) in bodies {
            module.functions.push(function(&names, &parsed, items, ty)?);
        }
        Ok(super::flat::flatten(&module))
    }
}

enum Projection<'a> {
    Body { selected: &'a str },
    Flat,
}

fn run() -> Result<(), String> {
    let arguments: Vec<String> = std::env::args().collect();
    let (input, output, projection) = match arguments.as_slice() {
        [_, mode, input, body] if mode == "body" => {
            (input, body, Projection::Body { selected: "$f" })
        }
        [_, mode, input, body, selected] if mode == "body" => {
            (input, body, Projection::Body { selected })
        }
        [_, mode, input, flat] if mode == "flat" => (input, flat, Projection::Flat),
        [_, input, body] => (input, body, Projection::Body { selected: "$f" }),
        _ => {
            return Err(
                "usage: bootstrap-assemble-body-oracle body SOURCE BODY [SELECTED] | flat SOURCE FLAT | SOURCE BODY".to_owned(),
            );
        }
    };
    let source = fs::read_to_string(input).map_err(|error| error.to_string())?;
    let bytes = match projection {
        Projection::Body { selected } => assemble::body_projection(&source, selected)?,
        Projection::Flat => assemble::module_flat_projection(&source)?,
    };
    fs::write(output, bytes).map_err(|error| error.to_string())?;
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
