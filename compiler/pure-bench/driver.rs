fn bounded_read(path: &str, bound: u64) -> Result<Vec<u8>, String> {
    use std::io::Read;
    let file = std::fs::File::open(path).map_err(|error| error.to_string())?;
    if file.metadata().map_err(|error| error.to_string())?.len() > bound {
        return Err(format!("{path}: byte bound {bound} exceeded"));
    }
    let mut bytes = Vec::new();
    file.take(bound.checked_add(1).ok_or("read bound overflow")?)
        .read_to_end(&mut bytes)
        .map_err(|error| error.to_string())?;
    if bytes.len() as u64 > bound {
        return Err(format!("{path}: byte bound {bound} exceeded"));
    }
    Ok(bytes)
}

fn parity(adapter: &mut Adapter, expected: &[u8]) -> Result<(), String> {
    adapter.reset();
    adapter
        .run()
        .map_err(|trap| format!("encoder trapped: {trap:?}"))?;
    if adapter.output().map_err(|trap| format!("{trap:?}"))? != expected {
        return Err("native output differs from exact oracle bytes".to_owned());
    }
    Ok(())
}

fn admission_checks() -> Result<(), String> {
    for length in [0, INPUT_BYTES_MAX] {
        if admit_input_length(length).map(u64::from) != Ok(length) {
            return Err("input admission rejected valid length".to_owned());
        }
    }
    for length in [
        INPUT_BYTES_MAX + 1,
        u64::from(u32::MAX) + 1,
        u64::from(u32::MAX) + 65,
        u64::MAX,
    ] {
        if admit_input_length(length) != Err(Trap::Bound("flat_bytes_max")) {
            return Err(
                "input admission accepted excess length or narrowed before checking".to_owned(),
            );
        }
    }
    Ok(())
}

fn reset_check(adapter: &mut Adapter) -> Result<(), String> {
    adapter.reset();
    if adapter.output() != Err(Trap::Lifecycle) {
        return Err("reset retained previous output or trap".to_owned());
    }
    Ok(())
}

fn recovery(adapter: &mut Adapter, expected: &[u8]) -> Result<(), String> {
    parity(adapter, expected)?;
    if adapter.run() != Err(Trap::Lifecycle) {
        return Err("returned phase allowed run without reset".to_owned());
    }
    let input = adapter.input.clone();
    reset_check(adapter)?;
    adapter.input = allocate(&[]).map_err(|trap| format!("{trap:?}"))?;
    if adapter.run() != Err(Trap::Index) {
        return Err("empty flat did not trap with Index".to_owned());
    }
    if adapter.output() != Err(Trap::Index) {
        return Err("trap retained output".to_owned());
    }
    if adapter.run() != Err(Trap::Lifecycle) {
        return Err("trapped phase allowed run without reset".to_owned());
    }
    reset_check(adapter)?;
    adapter.input = input;
    parity(adapter, expected)
}

fn main() -> Result<(), String> {
    let arguments: Vec<String> = std::env::args().collect();
    admission_checks()?;
    if let [_, flag, input, expected] = arguments.as_slice() {
        if flag == "--check" {
            let input = bounded_read(input, INPUT_BYTES_MAX.min(u64::from(u32::MAX)))?;
            let expected = bounded_read(expected, OUTPUT_BYTES_MAX)?;
            let mut adapter = Adapter::prepare(&input).map_err(|trap| format!("{trap:?}"))?;
            recovery(&mut adapter, &expected)?;
            println!("ok native exact-byte parity, admission and reset recovery");
            return Ok(());
        }
    }
    if let [_, flag, input] = arguments.as_slice() {
        if flag != "--trap" {
            return Err("expected --trap <flat-path>".to_owned());
        }
        let input = bounded_read(input, INPUT_BYTES_MAX.min(u64::from(u32::MAX)))?;
        let mut adapter = Adapter::prepare(&input).map_err(|trap| format!("{trap:?}"))?;
        if adapter.run().is_ok() {
            return Err("expected trap, encoder succeeded".to_owned());
        }
        println!("{:?}", adapter.output().unwrap_err());
        return Ok(());
    }
    let [_, input, expected, runs] = arguments.as_slice() else {
        return Err("usage: encoder-native <flat-path> <expected-wasm-path> <runs:u32> | --check <flat-path> <expected-wasm-path> | --trap <flat-path>".to_owned());
    };
    let runs: u32 = runs.parse().map_err(|_| "runs must be u32")?;
    if runs == 0 {
        return Err("runs must be positive".to_owned());
    }
    let input = bounded_read(input, INPUT_BYTES_MAX.min(u64::from(u32::MAX)))?;
    let expected = bounded_read(expected, OUTPUT_BYTES_MAX)?;
    let mut adapter = Adapter::prepare(&input).map_err(|trap| format!("{trap:?}"))?;
    recovery(&mut adapter, &expected)?;
    adapter.reset();
    let start = std::time::Instant::now();
    for _ in 0..runs {
        adapter
            .run()
            .map_err(|trap| format!("encoder trapped: {trap:?}"))?;
        std::hint::black_box(adapter.output().map_err(|trap| format!("{trap:?}"))?);
        adapter.reset();
    }
    let elapsed_ns = start.elapsed().as_nanos();
    parity(&mut adapter, &expected)?;
    println!(
        "runs,elapsed_ns,module_bytes\n{runs},{elapsed_ns},{}",
        expected.len()
    );
    Ok(())
}
