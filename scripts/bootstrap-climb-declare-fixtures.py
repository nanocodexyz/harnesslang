import argparse
import hashlib
import itertools
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE_BYTES_MAX = 131072
OPTIONS = ("cost", "failures", "wall", "best", "end", "candidates")
BASE_NUMBERS = ("evaluated", "pair", "wins", "pairs", "gate_failures")
BOOLS = ("running", "breach", "scored", "ok", "kept", "gated", "accepted")
TEXTS = ("breach_reason", "reason", "gate_reason")
HEADER_ITEMS = ("_climb_one", "_climb_two", "verdict", "climb_end", "cycle")


def position(source, needle, occurrence=0, offset=0):
    starts = []
    start = 0
    for _ in range(source.count(needle)):
        found = source.index(needle, start)
        starts.append(found)
        start = found + len(needle)
    at = starts[occurrence] + offset
    return [source[:at].count("\n") + 1, len(source[:at].rsplit("\n", 1)[-1]) + 1]


def climb(name="improve", options=(), metrics=1, propose="", measure="", rule=None):
    flags = set(options)
    clauses = "ledger log cycles cycles_max trials trials_max"
    if "cost" in flags:
        clauses += " cost budget_max propose propose_max trial trial_max"
    for flag, value in (("wall", "wall_max"), ("failures", "failures_max"),
                        ("end", "done"), ("candidates", "candidates_max")):
        if flag in flags:
            clauses += " " + flag + " " + value
    for index in range(metrics):
        clauses += " metric quality_" + str(index) + " higher at most score_max"
    actual_rule = rule or ("best by margin" if "best" in flags else "mean by margin")
    source = ("climb " + name + " over value " + clauses + " accept " + actual_rule +
              " { propose(old) { " + propose + " } measure(candidate) { " + measure + " } }")
    return source, {"name": name, "options": list(options), "metrics": metrics, "rule": actual_rule}


def wrapped(body, root="fn run()"):
    return "harness sample\n" + root + " {\n" + body + "\n}\n"


def fields(descriptor):
    flags = set(descriptor["options"])
    numbers = list(BASE_NUMBERS)
    if "cost" in flags:
        numbers += ["spent", "propose_spent", "trial_spent", "cost"]
    if "failures" in flags:
        numbers += ["streak"]
    if "wall" in flags:
        numbers += ["started"]
    if "best" in flags:
        numbers += ["base_best", "cand_best"]
    values = [[name, "u64"] for name in numbers]
    values += [[name, "bool"] for name in BOOLS]
    values += [[name, "text"] for name in TEXTS]
    values += [["verdict", "verdict"]]
    if "end" not in flags:
        values += [["end", "climb_end"]]
    capacity = "candidates_max" if "candidates" in flags else "_climb_one"
    values += [["proposals", "list<cycle," + capacity + ">"]]
    for index in range(descriptor["metrics"]):
        values += [[kind + "_" + str(index), "u64"] for kind in ("value", "base", "cand")]
    count = (18 + 3 * descriptor["metrics"] + 4 * ("cost" in flags) + ("failures" in flags) +
             ("wall" in flags) + 2 * ("best" in flags) - ("end" in flags))
    if len(values) != count:
        raise ValueError("fixture field arithmetic differs")
    prefix = "_climb_" + descriptor["name"] + "_"
    return [[prefix + name, ty] for name, ty in values]


def predicted(name, source, descriptors=(), state="append", original_state_fields=()):
    if len(source.encode("utf8")) > SOURCE_BYTES_MAX:
        raise ValueError("fixture exceeds source admission")
    prediction = {"status": "some" if descriptors else "none", "original_items_unchanged": True,
                  "original_program_name_unchanged": True}
    if descriptors:
        first_at = position(source, "climb " + descriptors[0]["name"])
        hidden = [field for descriptor in descriptors for field in fields(descriptor)]
        prediction.update({"climb_order": [value["name"] for value in descriptors],
                           "generated_items_prefix": list(HEADER_ITEMS), "state_merge": state,
                           "original_state_fields": list(original_state_fields),
                           "hidden_fields_in_order": hidden, "hidden_fields_count": len(hidden),
                           "all_generated_positions": first_at, "generated_names_distinct_at_same_position": True,
                           "logical_retained_end_tokens": 2, "original_items_unchanged": "except append hidden fields to first state",
                           "source_item_count_delta": 6 if state == "append" else 5})
    else:
        prediction.update({"logical_retained_end_tokens": 1, "source_item_count_delta": 0})
    return {"name": name, "source": source, "prediction": prediction}


def rejected(name, source, message, needle, occurrence=0, offset=0):
    return {"name": name, "source": source,
            "prediction": {"status": "error", "at": position(source, needle, occurrence, offset),
                           "message": message}}


def reserved_fixtures():
    cases = []
    declarations = (("constant", "const _climb_bad: u64 = 1"),
                    ("type", "type _climb_bad = value"),
                    ("tool", "tool _climb_bad() -> text effect none"),
                    ("fn", "fn _climb_bad() {}"),
                    ("invariant", "invariant _climb_bad: true"),
                    ("state field", "state { _climb_bad: u64 }"))
    for what, declaration in declarations:
        source = "harness sample\n" + declaration + "\n"
        message = what + " '_climb_bad': names starting with '_' are reserved"
        cases.append(rejected("reserved/no-climb-" + what.replace(" ", "-"), source, message, "_climb_bad"))
    ignored = {
        "code": "code _climb_bad { tools fetch steps steps_max }",
        "wallet": "wallet _climb_bad spend at most spend_max charge at most charge_max payments at most payments_max",
        "listing": "tools from listing(_climb_bad, tools_max)() effect none",
        "model": "model _climb_bad calls calls_max",
        "event": "on _climb_bad", "handler": "on _climb_bad() -> text {}",
        "spawn": 'spawn _climb_bad runs run from "child.hl"',
        "fork": "fork _climb_bad at latest",
        "parameter-local": 'fn run(_climb_bad: text) { let _climb_local = "x" }',
        "ordinary-underscore": "const _ordinary: u64 = 1",
    }
    for kind, declaration in ignored.items():
        cases.append(predicted("reserved/ignored-" + kind, "harness sample\n" + declaration + "\n"))
    repeated, _ = climb("same")
    source = wrapped(repeated + "\n" + repeated) + "const _climb_bad: u64 = 1\n"
    cases.append(rejected("reserved/precedes-duplicate", source,
                          "constant '_climb_bad': names starting with '_' are reserved", "_climb_bad"))
    return cases


def traversal_fixtures():
    cases = []
    a, da = climb("a")
    b, db = climb("b")
    c, dc = climb("c")
    for kind, body in (("if", "if true { " + a + " } else { " + b + " }"),
                       ("match", "match value { yes => { " + a + " } no => { " + b + " } }"),
                       ("loop", "loop step below steps_max { " + a + " " + b + " }"),
                       ("for", "for entry in entries { " + a + " " + b + " }")):
        cases.append(predicted("traversal/" + kind, wrapped(body), [da, db]))
    outer, do = climb("outer", propose=a, measure=b)
    cases.append(predicted("traversal/preorder-propose-measure", wrapped(outer + "\n" + c), [do, da, db, dc]))
    source = wrapped(a, "on run() -> text") + "fn another() { " + b + " }\non stop { " + c + " }\n"
    cases.append(predicted("traversal/root-item-order", source, [da, db, dc]))
    for kind, source in (("siblings", wrapped(a + "\n" + a)),
                         ("propose", wrapped(climb("a", propose=a)[0])),
                         ("cross-root", wrapped(a) + "on run() -> text { " + a + " }\n")):
        previous = position(source, "climb a", 0, len("climb "))
        message = "climb 'a' is already declared at " + ":".join(str(value) for value in previous)
        cases.append(rejected("duplicate/" + kind, source, message, "climb a", 1, len("climb ")))
    return cases


def resource_fixtures():
    cases = []
    for profile, bound in (("tiny", 4096), ("full", 131072)):
        header = "harness sample\n"
        source = header + " " * (bound + 1 - len(header))
        wire = "bound dc_source_bytes_max"
        cases.append({"name": "resource/" + profile + "-source-plus-one", "source": source,
                      "prediction": {"status": "bound", "wire": wire, "profile": profile,
                                     "admission_bytes": bound + 1, "reason": "input byte budget exceeded"}})
        minimum_fields = len(fields(climb()[1]))
        long_name = "n" * (bound // minimum_fields + 1)
        body, descriptor = climb(name=long_name)
        row = predicted("resource/" + profile + "-generated-budget", wrapped(body), [descriptor])
        row["prediction"].update({"status": "bound", "wire": "bound dc_generated_source_bytes_max",
                                  "profile": profile, "generated_source_bytes_lower_bound": len(long_name) * minimum_fields,
                                  "source_bytes": len(row["source"].encode()),
                                  "full_profile_override": "some" if profile == "tiny" else None,
                                  "tiny_profile_override": "bound dc_source_bytes_max" if profile == "full" else None})
        cases.append(row)
    return cases


def fixtures():
    cases = [predicted("no-climb/empty", "harness sample\n"),
             predicted("no-climb/state", "harness sample\nstate { value: text }\n")]
    a, da = climb()
    cases.append(predicted("state/absent", wrapped(a), [da]))
    for kind, source in (("before", "harness sample\nstate { value: text }\nfn run() { " + a + " }\n"),
                         ("after", wrapped(a) + "state { value: text }\n"),
                         ("multiple-first-only", "harness sample\nstate { value: text }\nstate { extra: u64 }\nfn run() { " + a + " }\n")):
        row = predicted("state/" + kind, source, [da], "first-state", ["value"])
        row["prediction"]["original_first_state_position"] = position(source, "state {")
        if kind == "multiple-first-only":
            row["prediction"]["later_state_fields_unchanged"] = ["extra"]
        cases.append(row)
    for flags in itertools.product((False, True), repeat=len(OPTIONS)):
        enabled = tuple(option for option, present in zip(OPTIONS, flags) if present)
        for metrics in (1, 2):
            body, descriptor = climb(options=enabled, metrics=metrics)
            name = "fields/" + ("+".join(enabled) or "minimal") + "/metrics-" + str(metrics)
            cases.append(predicted(name, wrapped(body), [descriptor]))
    for name, rule in (("sign", "sign at least wins_min"),
                       ("when", "when(before_value, after_value) after_value > before_value")):
        body, descriptor = climb(rule=rule)
        cases.append(predicted("rule/" + name, wrapped(body), [descriptor]))
    source = 'harness sample\ntype verdict = "user"\nfn run() { ' + a + " }\n"
    cases.append(predicted("boundary/nonreserved-type-collision", source, [da]))
    source = wrapped(a.replace("over value", "over missing_field"))
    cases.append(predicted("boundary/no-type-or-bound-check", source, [da]))
    for capacity in ("kept", "running", "failed", "u64", "cycle", "_climb_one"):
        body, descriptor = climb(options=("candidates",))
        body = body.replace("candidates candidates_max", "candidates " + capacity)
        row = predicted("candidates/name-text-collision-" + capacity, wrapped(body), [descriptor])
        for field in row["prediction"]["hidden_fields_in_order"]:
            if field[0].endswith("_proposals"):
                field[1] = "list<cycle," + capacity + ">"
        row["prediction"]["capacity_requires_name_token_kind"] = True
        cases.append(row)
    cases.extend(resource_fixtures())
    cases.extend(reserved_fixtures())
    cases.extend(traversal_fixtures())
    names = [value["name"] for value in cases]
    if len(set(names)) != len(names):
        raise ValueError("fixture names overlap")
    return cases


def mutants():
    return [
        {"name": "no-climb-branch-disabled", "anchor": "    let Some(first) = found.first() else {\n        return Ok(None);\n    };",
         "replacement": "    let first = found.first().expect(\"restored no-climb mutation\");",
         "witness": "no-climb/empty", "prediction": "no-climb path returns None, never panic or synthesize declarations"},
        {"name": "reserved-skipped", "anchor": "    reserved(source)?;", "replacement": "",
         "witness": "reserved/no-climb-constant", "prediction": "reserved name must be rejected even without a climb"},
        {"name": "duplicate-skipped", "anchor": "if let Some(previous) = names.insert(&climb.name.text, climb.name.at)",
         "replacement": "if let Some(previous) = None::<Position>", "witness": "duplicate/siblings", "prediction": "second global climb name rejected"},
        {"name": "nested-propose-skipped", "anchor": "            collect_block(&climb.propose.body, out);", "replacement": "",
         "witness": "traversal/preorder-propose-measure", "prediction": "outer,a,b,c traversal retained"},
        {"name": "nested-measure-skipped", "anchor": "            collect_block(&climb.measure.body, out);", "replacement": "",
         "witness": "traversal/preorder-propose-measure", "prediction": "measure body climbs retained"},
        {"name": "state-merge-skipped", "anchor": "Item::State(state) if !merged =>", "replacement": "Item::State(state) if !merged && false =>",
         "witness": "state/multiple-first-only", "prediction": "merge first state, do not append another"},
        {"name": "cost-fields-omitted", "anchor": "if climb.cost.is_some() {", "replacement": "if false {",
         "witness": "fields/cost/metrics-1", "prediction": "spent,propose_spent,trial_spent,cost must occur in order"},
        {"name": "failure-field-omitted", "anchor": "if climb.failures.is_some() {", "replacement": "if false {",
         "witness": "fields/failures/metrics-1", "prediction": "streak field retained"},
        {"name": "wall-field-omitted", "anchor": "if climb.wall.is_some() {", "replacement": "if false {",
         "witness": "fields/wall/metrics-1", "prediction": "started field retained"},
        {"name": "best-fields-omitted", "anchor": "if matches!(climb.rule, Rule::Best(_)) {", "replacement": "if false {",
         "witness": "fields/best/metrics-1", "prediction": "base_best,cand_best fields retained"},
        {"name": "explicit-end-field-added", "anchor": "if climb.end.is_none() {", "replacement": "if true {",
         "witness": "fields/end/metrics-1", "prediction": "explicit end suppresses hidden end"},
        {"name": "later-metric-omitted", "anchor": "for index in 0..climb.metrics.len() {", "replacement": "for index in 0..1 {",
         "witness": "fields/minimal/metrics-2", "prediction": "all value_N,base_N,cand_N fields retained"},
        {"name": "candidate-capacity-defaulted", "anchor": ".map_or(ONE, |name| name.text.as_str())", "replacement": ".map_or(ONE, |_| ONE)",
         "witness": "fields/candidates/metrics-1", "prediction": "explicit candidate capacity Name.text retained"},
    ]



def candidate_mutants():
    return [
        {"name": "reserved-before-none-skipped", "path": "compiler/climb/declare-traverse.hl",
         "anchor": "  let reserved = dt_reserved(tokens, offsets, events)", "replacement": '  let reserved = ""',
         "witness": "reserved/no-climb-constant"},
        {"name": "nested-climb-subtree-skipped", "path": "compiler/climb/declare-traverse.hl",
         "anchor": "        push out ex_out_word(cursor)\n", "replacement": "        push out ex_out_word(cursor)\n        cursor = dc_skip(events, cursor) - pg_event_bytes\n",
         "witness": "traversal/preorder-propose-measure"},
        {"name": "typed-generated-budget-guard-removed", "path": "compiler/climb/declare-generate.hl",
         "anchor": '  if len(raw) > dc_source_bytes_max - checked { return dc_failed("bound dc_generated_source_bytes_max") }',
         "replacement": "", "witness": "resource/tiny-generated-budget"},
        {"name": "all-states-merged", "path": "compiler/climb/declare-merge.hl",
         "anchor": "    if kind == 18 and not merged {", "replacement": "    if kind == 18 {",
         "witness": "state/multiple-first-only"},
        {"name": "generated-natural-positions-retained", "path": "compiler/climb/declare-transport.hl",
         "anchor": "    push out slice(original, first + 1, first + 9)",
         "replacement": "    push out slice(generated, cursor + 1, cursor + 9)", "witness": "state/absent"},
        {"name": "name-token-kind-comparison-removed", "path": "compiler/climb/declare-transport.hl",
         "anchor": "  if tokens[left] != tokens[right] { return false }", "replacement": "",
         "witness": "candidates/name-text-collision-kept"},
    ]


def pin(path):
    raw = path.read_bytes()
    return {"path": str(path), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description="Materialize permanent Climb declare predictions and unapplied Rust mutant specifications; never execute a candidate or oracle.")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--oracle-source", type=pathlib.Path)
    args = parser.parse_args()
    if args.out.exists():
        raise ValueError("refusing to replace fixture evidence: " + str(args.out))
    cases, changes, candidate_changes = fixtures(), mutants(), candidate_mutants()
    candidate_pins = []
    for value in candidate_changes:
        path = ROOT / value["path"]
        if path.read_text().count(value["anchor"]) != 1:
            raise ValueError("HL candidate anchor absent or ambiguous: " + value["name"])
        value["anchor_occurrences_in_source"] = 1
        value["target"] = "HL candidate mutation specification, not executed or killed"
        candidate_pins.append(pin(path.resolve()))
    for value in changes:
        value["target"] = "actual Rust oracle mutation specification, NOT an HL candidate mutant kill"
    names = {value["name"] for value in cases}
    for value in changes + candidate_changes:
        if value["witness"] not in names:
            raise ValueError("mutant witness absent: " + value["name"])
    oracle_pin = None
    if args.oracle_source is not None:
        oracle_pin = pin(args.oracle_source.resolve())
        source = args.oracle_source.read_text()
        for value in changes:
            if source.count(value["anchor"]) != 1:
                raise ValueError("mutant anchor absent or ambiguous: " + value["name"])
            value["anchor_occurrences_in_generated_oracle"] = 1
    for value in candidate_pins:
        if pin(pathlib.Path(value["path"])) != value:
            raise ValueError("HL candidate source changed during static anchor check")
    args.out.mkdir(parents=True)
    sources = []
    for index, row in enumerate(cases):
        path = args.out / (str(index).zfill(3) + ".hl")
        with path.open("x") as stream:
            stream.write(row["source"])
        sources.append({"name": row["name"], **pin(path.resolve())})
    manifest = {"kind": "permanent prediction fixtures, not observed semantic results", "source_ready_only": True,
                "executed": False, "semantic_parity": None, "mutant_kills": None,
                "counts": {"fixtures": len(cases), "rust_oracle_mutant_specifications": len(changes),
                           "hl_candidate_mutant_specifications": len(candidate_changes),
                           "option_combinations": 2 ** len(OPTIONS), "metric_counts": [1, 2]},
                "inputs": [pin(pathlib.Path(__file__).resolve())] + candidate_pins, "generated_oracle": oracle_pin,
                "cases": cases, "sources": sources, "mutants": changes, "candidate_mutants": candidate_changes,
                "claims": "Expected declaration fields/diagnostics only. No fabricated AST, parser implementation, oracle fallback, compiled mutant, or parity claim."}
    with (args.out / "predictions.json").open("x") as stream:
        stream.write(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
    print("bootstrap-climb-declare-fixtures: " + str(len(cases)) + " predictions; " + str(len(changes)) + " Rust and " + str(len(candidate_changes)) + " HL unapplied mutants")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("bootstrap-climb-declare-fixtures: " + str(error), file=sys.stderr)
        sys.exit(1)
