import argparse
import copy
import fractions
import hashlib
import json
import pathlib
import re
import selectors
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
STRATEGIES = ("fixed", "adaptive")
PAIRED_SEEDS = (0, 1, 2)
U64_MAX = 18446744073709551615
COMMAND_READ_BYTES_MAX = 65536
ROW_FIELDS = ("round", "evaluation", "hypothesis", "baseline", "candidate", "baseline_score", "candidate_score", "wins", "trials", "cost", "spent", "verdict", "reason", "gate_failures")


def constants(source):
    values = {}
    for name, value in re.findall(r"^const (\w+): u64 = (\w+)$", source, re.MULTILINE):
        values[name] = int(value) if value.isdigit() else values[value]
    return values


def latency(position, trial, landscape):
    stable = {2: 100, 3: 120, 5: 10, 7: 90}
    if position == 4:
        return ((130, 30), (150, 20), (110, 40))[landscape][trial]
    if position == 6:
        return (60, 95, 65)[landscape]
    if position == 8:
        return (50, 70, 55)[landscape]
    return stable.get(position, 180 + position)


def invalid_input(policy, options):
    exploration, local, jump = options
    if exploration > policy["cycles_max"]:
        return "exploration_every exceeds cycles_max"
    if local == 0 or local >= policy["positions_max"]:
        return "local_step outside position domain"
    if jump < local or jump >= policy["positions_max"]:
        return "jump_step outside local_step..positions_max"
    return None


def reference(strategy, seed, options, policy):
    invalid = invalid_input(policy, options)
    if invalid:
        return {"invalid": invalid}
    exploration, local, jump = options
    position, spent, rows, end = 2, 0, [], "cycles"
    admission = policy["propose_cost_max"] + 2 * policy["trials_max"] * policy["trial_cost_max"]
    for round_index in range(policy["cycles_max"]):
        if spent + admission > policy["cost_max"]:
            end = "budget"
            break
        step = local
        if strategy == "adaptive":
            if rows and rows[-1]["cycle"][11] != "kept":
                step = jump
            if exploration and (len(rows) + 1) % exploration == 0:
                step = jump
        candidate = (position + step) % policy["positions_max"]
        values = [round_index + 1, round_index + 1, strategy + " step", "x" * position, "x" * candidate, 0, 0, 0, 0, policy["propose_cost_max"], 0, "worse", "", 0]
        for trial in range(policy["trials_max"]):
            baseline_score = latency(position, trial, seed % policy["landscapes_max"])
            candidate_score = latency(candidate, trial, seed % policy["landscapes_max"])
            values[9] += 2 * policy["trial_cost_max"]
            values[5] += baseline_score
            if candidate == 5:
                values[11:14] = ["gated", "gate 1 (broken == 0)", 1]
                break
            values[6] += candidate_score
            values[7] += int(candidate_score < baseline_score)
            values[8] += 1
        if values[11] != "gated":
            if values[6] + policy["trials_max"] * policy["margin_units"] < values[5]:
                values[11] = "kept"
            else:
                values[12] = "mean latency does not beat the baseline's by more than margin_units"
        spent += values[9]
        values[10] = spent
        rows.append({"cycle": values})
        if values[11] == "kept":
            position = candidate
    return {"completed": ["x" * position, end, rows]}


def validate(actual, expected, policy):
    if actual != expected:
        raise ValueError("execution differs from independent exact ledger: " + json.dumps({"actual": actual, "expected": expected}, sort_keys=True))
    if "invalid" in actual:
        return
    config, end, rows = actual["completed"]
    assert end in ("budget", "cycles")
    assert len(rows) <= policy["ledger_max"]
    spent, baseline = 0, "xx"
    for index, tagged in enumerate(rows):
        row = dict(zip(ROW_FIELDS, tagged["cycle"], strict=True))
        assert row["round"] == index + 1
        assert row["evaluation"] == index + 1
        assert row["baseline"] == baseline
        assert row["trials"] <= policy["trials_max"]
        assert row["cost"] <= policy["propose_cost_max"] + 2 * policy["trials_max"] * policy["trial_cost_max"]
        spent += row["cost"]
        assert row["spent"] == spent
        assert spent <= policy["cost_max"]
        if row["verdict"] == "kept":
            assert row["gate_failures"] == 0
            assert row["trials"] == policy["trials_max"]
            assert row["candidate_score"] < row["baseline_score"]
            baseline = row["candidate"]
    assert config == baseline


def evidence_drill(policy):
    result = reference("adaptive", 0, (4, 1, 2), policy)
    rows = result["completed"][2]
    assert [row["cycle"][11] for row in rows] == ["worse", "kept", "gated", "kept", "worse", "kept"]
    assert rows[1]["cycle"][5:9] == [200, 160, 1, 2]
    assert latency(4, 0, 0) > latency(2, 0, 0)
    assert rows[2]["cycle"][9] == 3
    assert rows[-1]["cycle"][10] == 28
    assert result["completed"][1] == "budget"
    mutations = []
    for name in ("accept_gated", "cost_double_counted", "drop_loser", "prune_after_first_loss"):
        mutant = copy.deepcopy(result)
        altered = mutant["completed"][2]
        if name == "accept_gated":
            altered[2]["cycle"][11] = "kept"
        elif name == "cost_double_counted":
            altered[0]["cycle"][9] += 1
        elif name == "drop_loser":
            del altered[0]
        else:
            altered[1]["cycle"][6:9] = [130, 0, 1]
            altered[1]["cycle"][11] = "worse"
        try:
            validate(mutant, result, policy)
        except ValueError:
            mutations.append(name)
        else:
            raise AssertionError("ledger mutation escaped: " + name)
    return mutations


def command(arguments, args):
    process = subprocess.Popen([str(part) for part in arguments], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    streams, chunks, total = selectors.DefaultSelector(), {"stdout": [], "stderr": []}, 0
    deadline = time.monotonic() + args.command_seconds_max
    for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
        streams.register(stream, selectors.EVENT_READ, name)
    try:
        while streams.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("command_seconds_max exhausted")
            for key, _ in streams.select(remaining):
                chunk = key.fileobj.read1(min(COMMAND_READ_BYTES_MAX, args.command_bytes_max + 1 - total))
                if not chunk:
                    streams.unregister(key.fileobj)
                else:
                    total += len(chunk)
                    if total > args.command_bytes_max:
                        raise RuntimeError("command_bytes_max exhausted")
                    chunks[key.data].append(chunk)
        status = process.wait(timeout=max(0, deadline - time.monotonic()))
        stdout, stderr = (b"".join(chunks[name]) for name in ("stdout", "stderr"))
        if status:
            raise RuntimeError(f"command exited {status}: {arguments}: {stderr.decode(errors='replace')}")
        return stdout
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        streams.close()
        process.stdout.close()
        process.stderr.close()


def interpreter_result(journal):
    results = []
    for line in journal.decode().splitlines():
        record = json.loads(line)["record"]
        if "status" in record:
            finished = record["status"]["status"]["finished"]
            assert finished["outcome"] == "completed"
            results.append(finished["result"])
    if len(results) != 1:
        raise ValueError("expected one completed interpreter status")
    return results[0]


def allocated_execution(strategy, source, cases, args):
    source_path = args.out / (strategy + ".hl")
    source_path.write_text(source)
    module = args.out / (strategy + ".wasm")
    module.write_bytes(command([args.hl, "emit", "--target", "native-jsonl", source_path], args))
    counts = {"interpreter": 0, "compiled": 0, "replay": 0}
    for case_name, seed, options, expected, policy in cases:
        values = {"seed": seed, "exploration_every": options[0], "local_step": options[1], "jump_step": options[2]}
        call = [args.hl, "run", source_path, "--handler", "prompt", "--seed", str(seed)]
        for value in values.values():
            call.extend(["--arg", str(value)])
        journal = command(call, args)
        (args.out / (strategy + "-" + case_name + ".jsonl")).write_bytes(journal)
        actual = interpreter_result(journal)
        validate(actual, expected, policy)
        counts["interpreter"] += 1
        native_call = [args.host, "run", "--module", module, "--journal", args.out / (strategy + "-" + case_name), "--handler", "prompt", "--args", json.dumps(values)]
        native = json.loads(command(native_call, args))
        validate(native, expected, policy)
        assert native == actual
        counts["compiled"] += 1
        replay = json.loads(command(native_call, args))
        assert replay == native
        counts["replay"] += 1
    return counts


def describe(result, seed, policy):
    config, end, rows = result["completed"]
    mean = fractions.Fraction(sum(latency(len(config), trial, seed % policy["landscapes_max"]) for trial in range(policy["trials_max"])), policy["trials_max"])
    return {"final_position": len(config), "latency_mean": str(mean), "end": end, "spent": sum(row["cycle"][9] for row in rows), "evaluations": len(rows), "measurement_calls": sum((row["cycle"][9] - policy["propose_cost_max"]) // policy["trial_cost_max"] for row in rows), "accepted": sum(row["cycle"][11] == "kept" for row in rows), "gated": sum(row["cycle"][11] == "gated" for row in rows), "ledger": rows}


def paired_difference(fixed_rows, adaptive_rows):
    paired = list(zip(fixed_rows, adaptive_rows, strict=True))
    deltas = [fractions.Fraction(fixed["latency_mean"]) - fractions.Fraction(adaptive["latency_mean"]) for fixed, adaptive in paired]
    mean = sum(deltas) / len(deltas)
    return {"per_seed": [str(value) for value in deltas], "mean_exact": str(mean), "exact_fixture_mean_interval": [str(mean), str(mean)], "descriptive_seed_range": [str(min(deltas)), str(max(deltas))], "cost_saved_per_seed": [fixed["spent"] - adaptive["spent"] for fixed, adaptive in paired], "interpretation": "Exact finite deterministic fixture values, not confidence intervals. Seeds select three declared landscapes, not independent random samples. No extrapolation, general superiority or optimum claim."}


def fixed_budget_control(source, policy, args):
    control_policy = dict(policy, cost_max=15)
    options = (args.exploration_every, args.jump_step, args.jump_step)
    source = source.replace("const cost_max: u64 = 32", "const cost_max: u64 = 15")
    cases, rows = [], []
    for seed in PAIRED_SEEDS:
        expected = reference("fixed", seed, options, control_policy)
        validate(expected, expected, control_policy)
        rows.append(describe(expected, seed, control_policy))
        cases.append(("seed-" + str(seed), seed, options, expected, control_policy))
    report = {"policy": control_policy, "options": list(options), "source_sha256": hashlib.sha256(source.encode()).hexdigest(), "seeds": rows}
    if args.allocated:
        report["execution_counts"] = allocated_execution("fixed-budget-15-control", source, cases, args)
    return report


def arguments():
    parser = argparse.ArgumentParser(description="Deterministic bounded synthetic fixture comparison, not a model evaluation, stochastic search or optimality claim. No builds or network requests.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--reference-only", action="store_true", help="Python accounting drills only; does not establish .hl or compiled execution")
    mode.add_argument("--allocated", action="store_true", help="explicit root-allocated runtime; requires existing compiler and native host")
    parser.add_argument("--hl", type=pathlib.Path, default=ROOT / "target/release/hl")
    parser.add_argument("--host", type=pathlib.Path, default=ROOT / "hosts/native/target/release/hl-host")
    parser.add_argument("--out", type=pathlib.Path)
    parser.add_argument("--json-out", type=pathlib.Path, help="optional fresh JSON evidence path; never overwrites evidence")
    parser.add_argument("--exploration-every", type=int, default=4, help="caller policy: 0 disables scheduled exploration")
    parser.add_argument("--local-step", type=int, default=1)
    parser.add_argument("--jump-step", type=int, default=2)
    parser.add_argument("--command-seconds-max", type=int, default=120, help="caller process timeout policy, not a measured runtime")
    parser.add_argument("--command-bytes-max", type=int, default=16777216, help="caller combined stdout/stderr byte policy")
    args = parser.parse_args()
    if any(value < 0 or value > U64_MAX for value in (args.exploration_every, args.local_step, args.jump_step)):
        parser.error("strategy settings must fit u64")
    if args.command_seconds_max <= 0 or args.command_bytes_max <= 0:
        parser.error("command bounds must be positive")
    if args.json_out is not None:
        args.json_out = args.json_out.resolve()
        if args.json_out.exists():
            parser.error("--json-out must not already exist; preserve prior evidence")
    if args.allocated:
        if args.out is None or not args.hl.is_file() or not args.host.is_file():
            parser.error("--allocated requires --out and existing --hl and --host binaries; never builds")
        args.hl = args.hl.resolve()
        args.host = args.host.resolve()
        args.out = args.out.resolve()
        if args.out.exists():
            parser.error("--out must not already exist; preserve prior evidence")
        args.out.mkdir(parents=True)
    return args


def main():
    args = arguments()
    sources = {strategy: (ROOT / f"examples/climb_{strategy}.hl").read_text() for strategy in STRATEGIES}
    policies = {strategy: constants(source) for strategy, source in sources.items()}
    policy = policies["fixed"]
    assert policy == policies["adaptive"]
    options = (args.exploration_every, args.local_step, args.jump_step)
    if invalid_input(policy, options):
        raise ValueError(invalid_input(policy, options))
    assert policy["trials_max"] == 2
    mutation_names = evidence_drill(policy)
    report = {"mode": "compiled-and-interpreter" if args.allocated else "reference-only-not-execution-evidence", "paired_seeds": PAIRED_SEEDS, "options": dict(zip(("exploration_every", "local_step", "jump_step"), options)), "policy": policy, "source_sha256": {name: hashlib.sha256(source.encode()).hexdigest() for name, source in sources.items()}, "ledger_mutations_rejected": mutation_names, "resource_admission_budgets": [4, 5], "reference_cases_per_arm": {"fixed": 19, "adaptive": 13}, "arms": {}, "execution_counts": {}}
    report["command"] = [sys.executable, *sys.argv]
    report["runner_sha256"] = hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest()
    report["python_version"] = sys.version.split()[0]
    for strategy in STRATEGIES:
        cases = []
        report["arms"][strategy] = []
        for seed in PAIRED_SEEDS:
            result = reference(strategy, seed, options, policy)
            validate(result, result, policy)
            report["arms"][strategy].append(describe(result, seed, policy))
            cases.append(("seed-" + str(seed), seed, options, result, policy))
        for name, changed in (("zero-local", (4, 0, 2)), ("domain-local", (4, 16, 16)), ("small-jump", (4, 2, 1)), ("exploration-bound", (9, 1, 2))):
            cases.append((name, 0, changed, reference(strategy, 0, changed, policy), policy))
        if strategy == "fixed":
            tuned_options = (args.exploration_every, args.jump_step, args.jump_step)
            report["configured_fixed_control"] = []
            for seed in PAIRED_SEEDS:
                expected = reference(strategy, seed, tuned_options, policy)
                report["configured_fixed_control"].append(describe(expected, seed, policy))
                cases.append(("configured-fixed-" + str(seed), seed, tuned_options, expected, policy))
        if args.allocated:
            report["execution_counts"][strategy] = allocated_execution(strategy, sources[strategy], cases, args)
        for budget in (4, 5):
            bounded = dict(policy, cost_max=budget)
            bounded_source = sources[strategy].replace("const cost_max: u64 = 32", f"const cost_max: u64 = {budget}")
            assert bounded_source != sources[strategy]
            bounded_cases = []
            for seed in PAIRED_SEEDS:
                expected = reference(strategy, seed, options, bounded)
                validate(expected, expected, bounded)
                if budget == 4:
                    assert expected == {"completed": ["xx", "budget", []]}
                else:
                    assert len(expected["completed"][2]) == 1
                    assert expected["completed"][2][0]["cycle"][10] <= budget
                bounded_cases.append(("seed-" + str(seed), seed, options, expected, bounded))
            if args.allocated:
                name = strategy + "-budget-" + str(budget)
                report["execution_counts"][name] = allocated_execution(name, bounded_source, bounded_cases, args)
    report["fixed_budget_control"] = fixed_budget_control(sources["fixed"], policy, args)
    report["adoption_decision"] = {"status": "rejected-for-production-default", "reason": "The declared default experiment does not beat the configured fixed-step control, which matches its final qualities with cost cap15 instead of28 spent units. This is a separate rejected experiment, not a production-default change."}
    adaptive_rows = report["arms"]["adaptive"]
    report["paired_improvement"] = paired_difference(report["arms"]["fixed"], adaptive_rows)
    report["paired_vs_configured_fixed"] = paired_difference(report["configured_fixed_control"], adaptive_rows)
    report["paired_vs_configured_fixed_budget15"] = paired_difference(report["fixed_budget_control"]["seeds"], adaptive_rows)
    report["comparison_limit"] = "The default fixed local step is deliberately trapped by a local bump. A fixed strategy configured with the jump step reaches the same final qualities on all three default landscapes; adaptivity is not established as necessary or superior. All quality and cost values are synthetic units, not measured speedups."
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.allocated:
        (args.out / "report.json").write_text(rendered)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        if not args.allocated or args.json_out != args.out / "report.json":
            args.json_out.write_text(rendered)
    sys.stdout.write(rendered)


if __name__ == "__main__":
    main()
