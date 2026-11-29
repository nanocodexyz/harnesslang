import json
import pathlib
import struct
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE_PATH = ROOT / "scripts/bootstrap-check.py"
BASE_RAW = BASE_PATH.read_bytes()


def adapt():
    text = BASE_RAW.decode("utf8")
    replacements = (
        ('"bootstrap-check-oracle.py"', '"bootstrap-check-model-oracle.py"'),
        ('scripts/bootstrap-check.sh', 'scripts/bootstrap-check-model.sh'),
        ('"wire": "DCL1"', '"wire": "DCL2"'),
        ('PHASES = ("ok",', 'PHASES = ("prefix", "ok",'),
        ('semantic = phase in ("ok", "semantic_error")', 'semantic = phase in ("prefix", "ok", "semantic_error")'),
        ('if status == "ok":\n        result["projection"]', 'if status in ("prefix", "ok"):\n        result["projection"]'),
        ('"valid_declaration_cases": counts["ok"],', '"valid_declaration_cases": counts["ok"], "checked_prefix_cases": counts["prefix"],'),
        ('"strict model-free Const/Type semantic foundation only"', '"actual ordered prefix through model, sums and settings; frontier remains unchecked"'),
        ('"HL lexer -> internal HL whole-program parser -> strict Const/Type declarations"', '"HL lexer -> internal HL parser -> ordered prefix through settings; not a full checker"'),
    )
    for old, new in replacements:
        if text.count(old) != 1:
            raise ValueError("runner adapter anchor absent or ambiguous: " + old)
        text = text.replace(old, new)
    namespace = {"__file__": str(BASE_PATH), "__name__": "model_runner_foundation"}
    exec(compile(text, str(BASE_PATH), "exec"), namespace)
    return namespace


BASE = adapt()
PROGRAM, FRONT, ORACLE = BASE["PROGRAM"], BASE["FRONT"], BASE["ORACLE"]
ABSENT, SOURCE_BYTES_MAX = BASE["ABSENT"], BASE["SOURCE_BYTES_MAX"]
FOUNDATION_FIXTURES = BASE["fixtures"]
SYNTHETIC_REFS = set(range(ABSENT - 5, ABSENT))
WIRE_SETTINGS = 'settings(url: text = "u", headers: text = "h", head: text = "", tail: text = "")'
PRELUDE = "const cap: u64 = 2 const win: u64 = 100 const size: u64 = 64 "


def fixtures():
    cases = [case for case in FOUNDATION_FIXTURES() if not case["name"].startswith("unsupported/")]
    for case in PROGRAM.item_fixtures():
        name = case["name"].split("/", 1)[1]
        if name in ("empty", "const", "type-variants", "type-values"):
            continue
        phase = "semantic_error" if name in ("model", "model-minimal", "tool-full") else "prefix"
        cases.append(dict(name="frontier/" + name, source=case["source"], phase=phase))
    valid = {
        "minimal": "model infer calls cap",
        "climb-prefix-model-name": "model _climb_model calls cap",
        "settings-escapes": r'type mode = "line\n" | "quote\"" model infer calls cap settings(style: mode = "line\n")',
        "wide-calls": "const wide: u64 = 18446744073709551615 model infer calls wide",
        "wide-window": "const wide: u64 = 4294967296 model infer calls cap window wide",
        "reply-builtin-name": "type reply = done | ask(list<call, cap>) model infer calls cap reply reply",
        "zero-calls": "const zero: u64 = 0 model infer calls zero",
        "modes": "model infer calls cap modes fast, slow", "window": "model infer calls cap window win",
        "settings-bool": "model infer calls cap settings(flag: bool = true, off: bool = false)",
        "settings-enum": 'type mode = "" | "é🙂" model infer calls cap settings(style: mode = "é🙂")',
        "settings-stop": 'model infer calls cap window win settings(reason: stop = "end")',
        "custom": "type response = done(text, bool, u64) | asks(text, list<call, cap>, text) model infer calls cap reply response",
        "custom-before-regular": "type other = item type response = done | asks(list<call, cap>) model infer calls cap reply response",
        "custom-after-regular": "model infer calls cap reply response type response = asks(list<call, cap>) | done type other = item",
        "custom-enum": 'type mood = "ok" type response = done(mood) | asks(list<call, cap>) model infer calls cap reply response',
        "wire-anthropic": 'type response = answer(text, text) | calls(list<call, cap>, text, text) model infer calls cap reply response window win ' + WIRE_SETTINGS + ' wire anthropic',
        "wire-openai": 'type response = message(text, text, bool) | calls(list<call, cap>, text, text) model infer calls cap reply response window win ' + WIRE_SETTINGS + ' wire openai',
        "wire-reversed": 'type response = calls(list<call, cap>, text, text) | answer(text, text) model infer calls cap reply response window win ' + WIRE_SETTINGS + ' wire anthropic',
        "wire-extra-setting": 'type response = answer(text, text) | calls(list<call, cap>, text, text) model infer calls cap reply response window win settings(url: text = "", headers: text = "", head: text = "", tail: text = "", preamble: text = "p", flag: bool = true) wire anthropic',
    }
    frontier = {
        "pending-model-interrupt": "model infer calls cap window win interruptible by unknown, unknown",
        "handler": "model infer calls cap on run() -> text { return missing }",
        "function": "model infer calls cap fn f() -> text { return missing }",
        "notice": "model infer calls cap tools from listing(items, cap)() effect none",
        "notice-no-model": "tools from listing(items, cap)() effect none",
        "blob": "model infer calls cap tool fetch() -> blob<size> effect none",
        "blob-wide-bound": "const wide: u64 = 4294967296 model infer calls cap tool fetch() -> blob<wide> effect none",
        "attachment": "model infer calls cap tool fetch() -> text or blob<size> effect none",
        "blob-first-return-only": "model infer calls cap tool fetch() -> blob<size> or blob<cap> effect none",
        "blob-identical": "model infer calls cap tool a() -> blob<size> effect none tool b() -> blob<size> effect none",
        "wrapped-blob-unseen": "tool fetch() -> known<blob<size>> effect none",
        "notice-blob-window": "model infer calls cap window win tools from listing(items, cap)() effect none tool fetch() -> blob<size> effect none",
        "reserved-body-not-checked": "on run() -> text { let _climb_local = missing return _climb_local }",
        "all-items": 'model infer calls cap tool f() -> text effect none code c { tools f steps cap bytes size } wallet w spend at most cap charge at most cap payments at most cap tools from listing(items, cap)() effect none state { value: u64 } invariant stable: false fn x() {} on run() -> text {} on wake on stop {} spawn child runs run from "absent.hl" fork copy at latest',
    }
    invalid = {
        "duplicate": "model infer calls cap model other calls cap",
        "duplicate-before-window": "model infer calls cap window missing model other calls cap",
        "calls-before-duplicate": "model infer calls missing model other calls cap",
        "modes-before-duplicate": "model infer calls cap modes fast, fast model other calls cap",
        "wire-before-duplicate": "model infer calls cap wire unknown model other calls cap",
        "name-constant": "model cap calls cap", "builtin-name": "model len calls cap",
        "underscore-name": "model _infer calls cap", "bound-missing": "model infer calls missing",
        "modes-duplicate": "model infer calls cap modes fast, fast",
        "interrupt-without-window": "model infer calls cap interruptible by wake",
        "wire-unknown": "model infer calls cap window win wire other",
        "wire-without-window": "model infer calls cap wire anthropic",
        "window-missing": "model infer calls cap window missing",
        "window-zero": "const zero: u64 = 0 model infer calls cap window zero",
        "builtin-stop": "model infer calls cap window win type stop = value",
        "builtin-attempt": "model infer calls cap window win type attempt = value",
        "reply-missing": "model infer calls cap reply absent",
        "reply-text-enum": 'type response = "yes" model infer calls cap reply response',
        "reply-no-carrier": "type response = done(text) model infer calls cap reply response",
        "reply-duplicate-carrier": "type response = a(list<call, cap>) | b(list<call, cap>) model infer calls cap reply response",
        "reply-duplicate-field": "type response = a(list<call, cap>, list<call, cap>) model infer calls cap reply response",
        "reply-wrong-bound": "const same: u64 = 2 type response = a(list<call, same>) model infer calls cap reply response",
        "reply-nested-carrier": "type response = a(known<list<call, cap>>) model infer calls cap reply response",
        "reply-field-sum": "type other = x type response = a(other) | b(list<call, cap>) model infer calls cap reply response",
        "reply-failed": "type response = failed | a(list<call, cap>) model infer calls cap reply response",
        "reply-cycle-before-shape": "type response = a(response) model infer calls cap reply response",
        "reply-bytes": "type response = a(bytes<size>) | b(list<call, cap>) model infer calls cap reply response",
        "settings-u64": "model infer calls cap settings(n: u64 = 1)",
        "settings-text-unwired": 'model infer calls cap settings(s: text = "x")',
        "settings-missing-default": "model infer calls cap settings(flag: bool)",
        "settings-wrong-default": "model infer calls cap settings(flag: bool = 1)",
        "settings-expression-default": "model infer calls cap settings(flag: bool = not false)",
        "settings-enum-default": 'type mood = "ok" model infer calls cap settings(style: mood = "no")',
        "settings-duplicate": "model infer calls cap settings(flag: bool = true, flag: bool = false)",
        "settings-unknown": "model infer calls cap settings(flag: missing = true)",
        "settings-blob": "model infer calls cap settings(value: blob<size>)",
        "settings-nested-blob": "type box = box(blob<size>) model infer calls cap settings(value: box)",
        "settings-duplicate-before-default": "model infer calls cap settings(flag: bool, flag: bool = false)",
        "settings-blob-before-default": "model infer calls cap settings(flag: bool, later: blob<size>)",
        "settings-custom-reply-name": "type response = a(list<call, cap>) model infer calls cap reply response settings(x: list<reply, missing>)",
        "sum-custom-reply-name": "type response = a(list<call, cap>) type other = b(list<reply, missing>) model infer calls cap reply response",
        "settings-resolve-before-default": "model infer calls cap settings(flag: bool, later: missing)",
        "wire-missing-url": "model infer calls cap window win wire anthropic",
        "wire-url-bool": 'model infer calls cap window win settings(url: bool = true, headers: text = "", head: text = "", tail: text = "") wire anthropic',
        "wire-preamble-bool": 'model infer calls cap window win settings(url: text = "", headers: text = "", head: text = "", tail: text = "", preamble: bool = true) wire anthropic',
        "wire-default-reply": "model infer calls cap window win " + WIRE_SETTINGS + " wire anthropic",
        "wire-wrong-provider": valid["wire-anthropic"].replace("wire anthropic", "wire openai"),
        "wire-answer-order": valid["wire-openai"].replace("message(text, text, bool)", "message(text, bool, text)"),
        "wire-call-order": valid["wire-anthropic"].replace("calls(list<call, cap>, text, text)", "calls(text, list<call, cap>, text)"),
        "wire-extra-variant": valid["wire-anthropic"].replace("type response =", "type response = extra |"),
        "blob-names-before-model": "tool a() -> blob<missing> effect none tool b() -> blob<other> effect none",
        "blob-names-before-bound": "model infer calls cap tool a() -> blob<missing> effect none tool b() -> blob<other> effect none",
        "blob-no-model": "tool fetch() -> blob<size> effect none",
        "blob-unknown-bound": "model infer calls cap tool fetch() -> blob<missing> effect none",
        "blob-zero": "const zero: u64 = 0 model infer calls cap tool fetch() -> blob<zero> effect none",
        "blob-distinct-bound": "const equal: u64 = 64 model infer calls cap tool a() -> blob<size> effect none tool b() -> blob<equal> effect none",
        "precedence-constant-before-model": "const bad: bool = 1 model infer calls missing",
        "precedence-model-before-sum": "type t = a(missing) model infer calls missing",
        "precedence-window-before-blob": "model infer calls cap window missing tool f() -> blob<other> effect none",
        "precedence-blob-before-registration": "model infer calls cap tool f() -> blob<missing> effect none type u64 = x",
        "precedence-shape-before-settings": "type response = x model infer calls cap reply response settings(flag: missing)",
    }
    for group, values, phase in (("model", valid, "ok"), ("prefix", frontier, "prefix"), ("model-invalid", invalid, "semantic_error")):
        cases.extend({"name": group + "/" + name, "source": "harness sample\n" + PRELUDE + source,
                      "phase": phase, "expected_phase_basis": "source review only; not executed"}
                     for name, source in sorted(values.items()))
    for case in PROGRAM.statement_fixtures():
        if "/climb" in case["name"]:
            cases.append(dict(name="climb/" + case["name"], source=case["source"], phase="unsupported"))
    climb_case = next(case["source"] for case in cases if case["name"].startswith("climb/"))
    cases.append(dict(name="climb/before-semantic-error", source=climb_case.replace("harness sample", "harness sample const bad: bool = 1", 1), phase="unsupported"))
    for offset in (-1, 0, 1):
        size = SOURCE_BYTES_MAX + offset
        source = "harness sample" + " " * (size - len("harness sample"))
        cases.append(dict(name="source-bound/" + str(size), source=source,
                          phase="bound" if offset > 0 else "ok",
                          expected_phase_basis="source byte policy review only; not executed"))
    return cases


def postfix(rows, sums, constants):
    if not rows:
        raise ValueError("empty postfix type")
    for index, (kind, sum_id, bound, low, high) in enumerate(rows):
        if kind not in range(1, 10) or (kind in (5, 6, 7)) != (index > 0):
            raise ValueError("invalid postfix type shape")
        if kind == 4:
            if sum_id >= len(sums):
                raise ValueError("invalid nominal type reference")
        elif sum_id != ABSENT:
            raise ValueError("unexpected nominal type reference")
        if kind in (5, 8, 9):
            if constants.get(bound) != (low, high):
                raise ValueError("noncanonical type bound")
        elif (bound, low, high) != (ABSENT, 0, 0):
            raise ValueError("unexpected type bound")


def projection(raw):
    if len(raw) < 44 or raw[:4] != b"DCL2":
        raise ValueError("missing DCL2 header")
    version, name, *counts = struct.unpack_from("<10I", raw, 4)
    cc, sc, vc, fc, tc, mb, sb, uc = counts
    if version != 2 or name == ABSENT or sc < 3 or any(count > SOURCE_BYTES_MAX + 3 for count in counts[:5]):
        raise ValueError("invalid DCL2 counts")
    sizes = (16, 8, 16, 8, 20)
    fixed = 44 + sum(count * size for count, size in zip(counts[:5], sizes))
    if len(raw) != fixed + mb + sb + uc * 8:
        raise ValueError("DCL2 section lengths differ")
    cursor, sections = 44, []
    for count, size in zip(counts[:5], sizes):
        sections.append([struct.unpack_from("<" + "I" * (size // 4), raw, cursor + i * size) for i in range(count)])
        cursor += count * size
    constants, sums, variants, fields, types = sections
    bounds = {token: (low, high) for token, low, high, zero in constants}
    if len(bounds) != cc or any(row[3] for row in constants) or sums[0] != (ABSENT, 0):
        raise ValueError("invalid constants or call sum")
    for token, kind in sums:
        if kind not in (0, 1) or token > ABSENT - 5 and token not in SYNTHETIC_REFS and token != ABSENT:
            raise ValueError("invalid sum reference")
    field_cursor = 0
    for sum_id, token, first, count in variants:
        if sum_id >= sc or first != field_cursor or first + count > fc:
            raise ValueError("invalid variant field order")
        field_cursor += count
    if field_cursor != fc:
        raise ValueError("unreferenced fields")
    type_cursor = 0
    for first, count in fields:
        if first != type_cursor or first + count > tc:
            raise ValueError("invalid field type range")
        postfix(types[first:first + count], sums, bounds)
        type_cursor += count
    if type_cursor != tc:
        raise ValueError("unreferenced field types")
    model = raw[fixed:fixed + mb]
    if mb and (mb < 80 or mb % 4 or mb != 80 + struct.unpack_from("<I", model, 76)[0] * 4):
        raise ValueError("invalid model record")
    if mb:
        words = struct.unpack("<" + "I" * (mb // 4), model)
        if bounds.get(words[1]) != words[2:4] or words[7] not in (0, 1, 2):
            raise ValueError("invalid model calls/wire")
        for offset in (8, 14):
            token, low, high = words[offset:offset + 3]
            if token == ABSENT:
                if low or high:
                    raise ValueError("absent model bound has a value")
            elif bounds.get(token) != (low, high):
                raise ValueError("invalid model bound")
    settings = raw[fixed + mb:fixed + mb + sb]
    settings_count = setting_projection(settings, sums, bounds)
    frontier = [struct.unpack_from("<2I", raw, fixed + mb + sb + i * 8) for i in range(uc)]
    if any(kind not in range(13, 26) for kind, _ in frontier):
        raise ValueError("invalid unchecked frontier kind")
    if any(left[1] >= right[1] for left, right in zip(frontier, frontier[1:])):
        raise ValueError("frontier is not in source order")
    return dict(constants=cc, sums=sc, variants=vc, fields=fc, type_nodes=tc,
                model_present=bool(mb), settings=settings_count, unchecked_frontier=frontier)


def setting_projection(raw, sums, constants):
    if len(raw) < 4:
        raise ValueError("missing settings count")
    count = struct.unpack_from("<I", raw)[0]
    if count > SOURCE_BYTES_MAX:
        raise ValueError("settings exceed source bound")
    at = 4
    names = set()
    for _ in range(count):
        if at + 8 > len(raw):
            raise ValueError("truncated setting header")
        name, size = struct.unpack_from("<2I", raw, at)
        at += 8
        if name == ABSENT or name in names or size % 20 or at + size + 8 > len(raw):
            raise ValueError("invalid setting record")
        names.add(name)
        postfix(list(struct.iter_unpack("<5I", raw[at:at + size])), sums, constants)
        at += size
        kind, size = struct.unpack_from("<2I", raw, at)
        at += 8
        if kind not in (1, 2, 3) or at + size > len(raw):
            raise ValueError("invalid setting literal")
        value = raw[at:at + size]
        if kind == 1 and size != 8 or kind == 2 and (size != 4 or struct.unpack("<I", value)[0] not in (0, 1)):
            raise ValueError("invalid scalar setting default")
        if kind == 3:
            value.decode("utf8")
        at += size
    if at != len(raw):
        raise ValueError("trailing settings data")
    return count


def protocol(data):
    if data == b"unsupported check prefix climb":
        return {"status": "unsupported", "reason": "actual ASTClimb declaration expansion not ported"}
    prefix = data.startswith(b"pf ")
    value = PROGRAM.protocol(b"ok " + data[3:] if prefix else data)
    if value["status"] == "ok":
        value["projection"] = projection(value["raw"])
        if prefix != bool(value["projection"]["unchecked_frontier"]):
            raise ValueError("success/prefix status disagrees with unchecked frontier")
        if prefix:
            value["status"] = "prefix"
    return value


def provenance(args):
    consumed_base = {"path": str(BASE_PATH), "sha256": FRONT.digest(BASE_RAW)}
    if FRONT.pin(BASE_PATH) != consumed_base:
        raise ValueError("consumed foundation runner changed before provenance")
    composition = json.loads(args.composition.read_bytes())
    composer_path = ROOT / "scripts/bootstrap-check-model-build.py"
    composer = BASE["module"]("model_composer", composer_path.name)
    paths = [composer_path, ROOT / "scripts/bootstrap-check-build.py", ROOT / "scripts/bootstrap-program-build.py"]
    paths.extend(ROOT / "compiler/front" / name for name in composer.PROGRAM_PARTS)
    paths.extend(ROOT / "compiler/check" / name for name in composer.CHECK_PARTS)
    paths = sorted(set(paths))
    if composition.get("full_checker") is not False or composition.get("source_ready_only") is not True:
        raise ValueError("invalid source-only model composition")
    pins = BASE["pin_inventory"](composition.get("inputs"), paths, True)
    pins.append(BASE["pin_value"](composition.get("output"), args.program))
    if composer.compose({path: path.read_bytes() for path in paths}, ROOT / "scripts/bootstrap-program-build.py") != args.program.read_bytes():
        raise ValueError("model checker differs from exact current composition")
    oracle = json.loads(args.oracle_manifest.read_bytes())
    if oracle.get("kind") != ORACLE.KIND or oracle.get("wire") != "DCL2" or oracle.get("passes") != ORACLE.PASSES or oracle.get("full_checker") is not False:
        raise ValueError("invalid actual model prefix oracle manifest")
    source_paths = ORACLE.source_paths()
    paths = sorted(set(source_paths + ORACLE.rust_sources() + [ORACLE.RLIB]))
    pins.extend(BASE["pin_inventory"](oracle.get("inputs"), paths))
    pins.append(BASE["pin_value"](oracle.get("rlib"), ORACLE.RLIB))
    generated = pathlib.Path(oracle["generated"]["path"])
    pins.append(BASE["pin_value"](oracle["generated"], generated))
    source, entities = ORACLE.generate({path: path.read_bytes() for path in source_paths})
    if generated.read_bytes() != source or oracle.get("extracted_entities") != entities:
        raise ValueError("model oracle is not exact current source extraction")
    built = oracle.get("oracle_build")
    if not isinstance(built, dict) or type(built.get("returncode")) is not int or built["returncode"] != 0:
        raise ValueError("model oracle lacks a successful pinned compilation")
    pins.append(BASE["pin_value"](built.get("executable"), args.oracle))
    command = built.get("command")
    if not isinstance(command, list) or len(command) != 10:
        raise ValueError("invalid model oracle compiler command")
    rustc = pathlib.Path(command[0])
    sysroot = rustc.parent.parent
    expected = [str(rustc), "--edition=2024", "-O", "--sysroot", str(sysroot), "--extern", "harnesslang=" + str(ORACLE.RLIB), str(generated), "-o", str(args.oracle)]
    if command != expected:
        raise ValueError("model oracle compiler command differs")
    tools = [rustc, *sorted((sysroot / "lib").rglob("*.rlib")), *sorted((sysroot / "lib").rglob("*.so*"))]
    pins.extend(BASE["pin_inventory"](built.get("tools"), sorted({path.resolve() for path in tools})))
    pins.extend(BASE["pin_value"](built.get(name)) for name in ("stdout", "stderr"))
    pins.extend(FRONT.pin(path) for path in (args.composition, args.oracle_manifest, pathlib.Path(__file__), BASE_PATH,
                                         ROOT / "scripts/bootstrap-check-oracle.py", ROOT / "scripts/bootstrap-check-model-oracle.py"))
    if FRONT.pin(BASE_PATH) != consumed_base:
        raise ValueError("consumed foundation runner changed during provenance")
    pins.append(consumed_base)
    return pins


def source_mutations():
    foundation = tuple(dict(value, before="if cycle == 1 { return ck_error", after="if cycle == 3 { return ck_error")
                       if value["name"] == "cycle-rejection" else value
                       for value in BASE["source_mutations_foundation"]())
    return foundation + (
        {"name": "model-window-zero", "before": "if low == 0 and high == 0 {\n        return ck_failed", "after": "if low == pg_absent and high == 0 {\n        return ck_failed", "case": "model-invalid/window-zero"},
        {"name": "model-wire-provider", "before": 'if word == "anthropic" { kind = "1" }', "after": 'if word == "anthropic" { kind = "2" }', "case": "model/wire-anthropic"},
        {"name": "model-notice-shape", "before": "return cm_model_set(model_data, 13, 5)", "after": "return cm_model_set(model_data, 13, 4)", "case": "prefix/notice"},
        {"name": "model-blob-attached", "before": "var attached = 5", "after": "var attached = 4", "case": "prefix/blob"},
        {"name": "reply-carrier-field", "before": "out = cm_model_set(out, 6, field)", "after": "out = cm_model_set(out, 6, 0)", "case": "model/custom"},
        {"name": "settings-text-unwired", "before": "if wired and kind == ct_ir_text { accepted = true }", "after": "if kind == ct_ir_text { accepted = true }", "case": "model-invalid/settings-text-unwired"},
        {"name": "settings-bool-default", "before": "push truth ex_out_word(ck_word(events, root + 2 * pg_word_bytes))", "after": "push truth ex_out_word(0)", "case": "model/settings-bool"},
        {"name": "wire-required-setting", "before": "if required < cs_wire_settings_count {", "after": "if false {", "case": "model-invalid/wire-missing-url"},
        {"name": "settings-enum-membership", "before": "if name == value { return true }", "after": "if name != value { return true }", "case": "model-invalid/settings-enum-default"},
        {"name": "settings-enum-kind", "before": "return ck_word(sums, at + pg_word_bytes) == 1", "after": "return ck_word(sums, at + pg_word_bytes) == 0", "case": "model/settings-enum"},
        {"name": "wire-reply-shape", "before": 'if count == 2 and shaped { return "" }', "after": 'if count == 2 { return "" }', "case": "model-invalid/wire-wrong-provider"},
        {"name": "wire-openai-arity", "before": 'if wire == 2 { answer = "message" expected = 3 }', "after": 'if wire == 2 { answer = "message" expected = 2 }', "case": "model/wire-openai"},
    )


BASE["source_mutations_foundation"] = BASE["source_mutations"]
BASE.update(fixtures=fixtures, protocol=protocol, projection=projection, provenance=provenance, source_mutations=source_mutations)


if __name__ == "__main__":
    try:
        sys.exit(BASE["main"]())
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        print("bootstrap-check-model: " + str(error), file=sys.stderr)
        sys.exit(1)
