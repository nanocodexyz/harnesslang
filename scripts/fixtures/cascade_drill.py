import argparse
import hashlib
import json
import pathlib
import subprocess


ROOT = pathlib.Path(__file__).resolve().parents[2]
FUNCTIONS = ("turn_done", "verdict", "escalate", "select_model")


def block(source, prefix):
    start = source.index(prefix)
    end = source.index("\n}", start) + 2
    return source[start:end]


def transition_program(source):
    constants = [line for line in source.splitlines() if line.startswith(("const finish_checks_max:", "const reviews_max:", "const verdict_lines_max:"))]
    bounds = {line.split()[1].rstrip(":"): int(line.rsplit("=", 1)[1]) for line in constants}
    constants.append(f"const probe_steps_max: u64 = {bounds['finish_checks_max'] + bounds['reviews_max'] + 1}")
    functions = "\n\n".join(block(source, "fn " + name + "(") for name in FUNCTIONS)
    return '''harness cascade_probe
''' + "\n".join(constants) + '''
state {
  final_words: text
  next_input: text
  checking: bool
  verdict_pass: bool
  verdict_rest: text
  escalate_id: text
  escalated: bool
  checks_left: u64
  review_url: text
  reviews: u64
  finished: bool
  request_model: text
  model_id: text
  verbose: bool
  trace: text
  composed: bool
  effort: text
}
invariant checks_bounded: checks_left <= finish_checks_max
invariant reviews_bounded: reviews <= reviews_max
fn compose() { composed = true }
fn escalate_ask() { next_input = "ESCALATE" }
fn finish_check() { next_input = "CHECK" }
fn review() { next_input = "REVIEW" }
fn start_turn(input: text, first_round: u64) {
  trace = trace ++ ";" ++ input ++ "@" ++ request_model
  if composed { trace = trace ++ ":composed" }
}
''' + functions + '''
on transition(checks: u64, verdict_text: text, target: text, prior: bool, review_enabled: bool) -> text
  requires checks <= finish_checks_max
{
  model_id = "base"
  request_model = "stale"
  escalate_id = target
  escalated = prior
  checks_left = checks
  if review_enabled { review_url = "mock" }
  compose()
  composed = false
  select_model()
  trace = request_model
  turn_done("initial answer", 0)
  loop step below probe_steps_max {
    if not finished {
      if step == 0 { turn_done(verdict_text, step + 1) } else { turn_done("VERDICT: PASS", step + 1) }
    }
  }
  if not finished { return "unfinished:" ++ trace }
  return trace
}
on classify(words: text) -> bool {
  verdict(words)
  return verdict_pass
}
'''


def configure_program(source, dirty):
    configure = block(source, "on configure(")
    setup = '\n  probed = true\n  env_haskey = "yes"\n  env_base = "plain"\n'
    if dirty:
        setup += '  escalated = true\n  effort = "high"\n  request_model = "stale"\n'
    changed = configure.replace("\n{", "\n{" + setup, 1) if "\n{" in configure else configure.replace(" {", " {" + setup, 1)
    old = 'return completed("")'
    assert changed.count(old) == 1
    replacement = '''scratch = ""
  match effort {
    "medium" => { scratch = "medium" }
    "low" => { scratch = "low" }
    "high" => { scratch = "high" }
    "xhigh" => { scratch = "xhigh" }
  }
  if not contains(head, "\\\"model\\\":\\\"" ++ request_model ++ "\\\"") { return failed("main model mismatch") }
  if not contains(review_head, "\\\"model\\\":\\\"" ++ request_model ++ "\\\"") { return failed("review model mismatch") }
  if checks_wanted == 0 { return completed(request_model ++ "|" ++ scratch ++ "|0") }
  if checks_wanted == 1 { return completed(request_model ++ "|" ++ scratch ++ "|1") }
  return completed(request_model ++ "|" ++ scratch ++ "|2")'''
    changed = changed.replace(old, replacement)
    assert changed != configure
    return source.replace(configure, changed)


def expected_transitions():
    values = []
    for checks in range(3):
        for target in ("", "target", "other-target"):
            for prior in (False, True):
                for report, passed in (("VERDICT: PASS", True), ("VERDICT: FAIL", False), ("unverified", False)):
                    selected = target if prior and target else "base"
                    result = selected
                    if checks:
                        result += ";CHECK@" + selected
                        if not passed and target and not prior:
                            selected = target
                            result += ";ESCALATE@" + selected + ":composed"
                        if checks == 2:
                            result += ";CHECK@" + selected + (":composed" if not passed and target and not prior else "")
                    values.append(([str(checks), report, target, str(prior).lower(), "false"], result))
    values += [(["0", "DONE", "", "false", "true"], "base;REVIEW@base;REVIEW@base")]
    return values


def execute(hl, program, handler, arguments, timeout):
    command = [str(hl), "run", str(program), "--handler", handler]
    for argument in arguments:
        command += ["--arg", argument]
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"command rejected: {command}\n{result.stderr}")
    finishes = []
    for line in result.stdout.splitlines():
        status = json.loads(line).get("record", {}).get("status", {}).get("status", {})
        if "finished" in status:
            finishes.append(status["finished"])
    if len(finishes) != 1 or finishes[0].get("outcome") != "completed":
        raise RuntimeError(f"no unique completed probe: {command}")
    return finishes[0]["result"]


def verify_transitions(args, program):
    for arguments, expected in expected_transitions():
        actual = execute(args.hl, program, "transition", arguments, args.timeout_seconds)
        if actual != expected:
            raise RuntimeError(f"transition {arguments}: expected {expected!r}, got {actual!r}")
    verdicts = [("VERDICT: PASS", True), (" checked\nVERDICT: PASS \n", True), ("prefix VERDICT: PASS", False), ("VERDICT: FAIL", False), ("VERDICT: PASS\nnot verified", False), ("\n".join(["VERDICT: PASS"] * 8), True), ("\n".join(["VERDICT: PASS"] * 9), False), ("", False)]
    for words, expected in verdicts:
        if execute(args.hl, program, "classify", [words], args.timeout_seconds) != expected:
            raise RuntimeError(f"verdict mismatch: {words!r}")
    return len(expected_transitions()) + len(verdicts)


def verify_configure(args, source, directory):
    count = 0
    for dirty in (False, True):
        program = directory / f"configure-{dirty}.hl"
        program.write_text(configure_program(source, dirty))
        for model in ("gpt-6-luna", "gpt-6-sol", "gpt-6-terra"):
            for effort, checks in (("default", "0"), ("medium", "1"), ("high", "2")):
                for target in ("", "target", "other-target"):
                    selected = target if dirty and target else model
                    chosen = effort if effort != "default" else ("low" if model.endswith(("-sol", "-terra")) else ("high" if dirty else "medium"))
                    actual = execute(args.hl, program, "configure", [model, effort, checks, "", ".", target], args.timeout_seconds)
                    if actual != {"completed": selected + "|" + chosen + "|" + checks}:
                        raise RuntimeError(f"configure mismatch: {dirty, model, effort, target}: {actual!r}")
                    count += 1
    return count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hl", type=pathlib.Path, default=ROOT / "target/release/hl")
    parser.add_argument("--source", type=pathlib.Path, default=ROOT / "examples/codex_agent.hl")
    parser.add_argument("--out", type=pathlib.Path, default=ROOT / "output/quality-cascade")
    parser.add_argument("--timeout-seconds", type=int, default=30)
    parser.add_argument("--static", action="store_true")
    args = parser.parse_args()
    if args.timeout_seconds <= 0:
        parser.error("timeout must be positive")
    args.out.mkdir(parents=True, exist_ok=True)
    source = args.source.read_text()
    program = args.out / "transition.hl"
    program.write_text(transition_program(source))
    evidence = {"source_sha256": hashlib.sha256(source.encode()).hexdigest(), "scope": "source-extracted control flow with stub phase endpoints; full configure with skipped environment probe; no model requests", "runtime_cases": 0}
    evidence["extracted_functions"] = {name: hashlib.sha256(block(source, "fn " + name + "(").encode()).hexdigest() for name in FUNCTIONS}
    if not args.static:
        evidence["hl_sha256"] = hashlib.sha256(args.hl.read_bytes()).hexdigest()
        evidence["runtime_cases"] = verify_transitions(args, program) + verify_configure(args, source, args.out)
        mutants = {
            "wrong-target": ('request_model = escalate_id', 'request_model = model_id'),
            "drop-sticky-guard": ('and not escalated and not verdict_pass', 'and not verdict_pass'),
            "skip-pass-check": ('else if checks_left > 0 {', 'else if checks_left > 0 and not verdict_pass {'),
            "skip-compose": ('  compose()\n  escalate_ask()', '  escalate_ask()'),
            "accept-prefix": ('verdict_pass = verdict_pass and verdict_rest == ""', 'verdict_pass = verdict_pass'),
        }
        caught = []
        for name, (old, new) in mutants.items():
            if source.count(old) != 1:
                raise RuntimeError(f"mutation anchor drift: {name}")
            path = args.out / f"mutant-{name}.hl"
            path.write_text(transition_program(source.replace(old, new)))
            try:
                verify_transitions(args, path)
            except RuntimeError as error:
                if "command rejected:" in str(error):
                    raise RuntimeError(f"mutant must execute, not fail compilation: {name}") from error
                caught.append(name)
            else:
                raise RuntimeError(f"mutant survived: {name}")
        evidence["caught_mutants"] = caught
    (args.out / "evidence.json").write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps(evidence))


if __name__ == "__main__":
    main()
