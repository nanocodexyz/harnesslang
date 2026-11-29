import argparse
import hashlib
import json
import math
import os
import pathlib
import subprocess
import time


ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = "0ea6ed9d3736c9289c182cb9e26990d5f6ddfab6"
SOURCES = {
    "examples/codex_agent.hl": "6675a5dd5616ec6546cf88ca0e1e95cb6f1fd9dd07a671b92942b3fe8ae0b045",
    "examples/entry.hl": "58c955003f3bf62d49c9c8ab1367903dc07a77732fde8bb4063520b225cd411e",
}
CHEAP = "gpt-6-luna"
TARGET = "gpt-6.1-sol"
RECONFIGURED = "gpt-6-reconfigured-luna"
FINISH = "Before this task is done, check it by running commands"
ESCALATE = "Your last report does not show every check passing."
REVIEW = "<task>"
PORT_POLLS = 100
PORT_POLL_SECONDS = 0.05


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def source_identity():
    found = {name: digest(ROOT / name) for name in SOURCES}
    if found != SOURCES:
        raise ValueError("canonical source differs from the pinned source-only design")
    return found


def expectation(model, effort, role, last_user, step):
    return {"model": model, "effort": effort, "role": role,
            "last_user_prefix": last_user, "script_step": step}


def scenario(name, checks, requested=None, later=False):
    count = 2 if checks is None else checks
    effort = "medium" if requested is None else requested
    script = [{"answer": "Initial report."}]
    expected = [expectation(CHEAP, effort, "main", "first task", 0)]
    if count:
        script += [{"answer": "VERDICT: FAIL"}, {"answer": "VERDICT: PASS"}]
        expected += [expectation(CHEAP, effort, "main", FINISH, 1),
                     expectation(TARGET, effort, "main", ESCALATE, 2)]
        for step in range(3, count + 2):
            script.append({"answer": "VERDICT: PASS"})
            expected.append(expectation(TARGET, effort, "main", FINISH, step))
    active = TARGET if count else CHEAP
    step = len(script)
    script.append({"answer": "DONE"})
    expected.append(expectation(active, "low", "review", REVIEW, step))
    phases = [{"input": "first task", "expected": list(expected),
               "output": "VERDICT: PASS\n" if count else "Initial report.\n"}]
    if later:
        follow = [expectation(active, effort, "main", "later task", step)]
        for index in range(count):
            at = step + index + 1
            script.append({"answer": "VERDICT: FAIL" if index == 0 else "VERDICT: PASS"})
            follow.append(expectation(active, effort, "main", FINISH, at))
        step = len(script)
        script.append({"answer": "DONE"})
        follow.append(expectation(active, "low", "review", REVIEW, step))
        phases.append({"input": "later task", "expected": follow, "output": "VERDICT: PASS\n"})
        final = [expectation(active, "high", "main", "reconfigured task", step),
                 expectation(active, "low", "review", REVIEW, step + 1)]
        script.append({"answer": "DONE"})
        phases.append({"input": "reconfigured task", "expected": final,
                       "model": RECONFIGURED, "effort": "high", "checks": 0, "output": "DONE\n"})
    return {"name": name, "checks": checks, "effort": requested,
            "script": script, "phases": phases}


def scenarios():
    result = [scenario("default2-sticky", None, later=True)]
    result += [scenario(f"checks{count}", count) for count in range(3)]
    result += [scenario(f"effort-{effort}", 1, effort) for effort in ("low", "high", "xhigh")]
    return result


def read_bounded(path, maximum):
    if path.stat().st_size > maximum:
        raise ValueError(f"evidence exceeds --evidence-bytes-max: {path}")
    return path.read_text()


def requests_at(path, maximum):
    if not path.exists():
        return []
    return [json.loads(line) for line in read_bounded(path, maximum).splitlines()]


def request_trace(request):
    items = request["input"]
    users = [item for item in items if item.get("role") == "user"]
    if not users:
        raise ValueError("outgoing request has no user message")
    content = users[-1]["content"]
    if isinstance(content, str):
        last = content
    else:
        last = "".join(part.get("text", "") for part in content)
    role = "review" if request["instructions"].startswith("You review the work") else "main"
    return {"model": request["model"], "effort": request["reasoning"]["effort"],
            "role": role, "last_user": last,
            "script_step": sum(item.get("type") == "reasoning" for item in items)}


def verify_trace(requests, expected):
    observed = [request_trace(request) for request in requests]
    if len(observed) != len(expected):
        raise ValueError(f"request count differs: expected {len(expected)}, got {len(observed)}")
    for index, (actual, wanted) in enumerate(zip(observed, expected)):
        for key in ("model", "effort", "role", "script_step"):
            if actual[key] != wanted[key]:
                raise ValueError(f"request {index} {key}: expected {wanted[key]!r}, got {actual[key]!r}")
        if not actual["last_user"].startswith(wanted["last_user_prefix"]):
            raise ValueError(f"request {index} last user message differs")
    return observed



def verify_output(actual, expected):
    if actual != expected:
        raise ValueError("printed final answer differs from the fixed expected answer")


def verify_replay(before, after):
    if after != before:
        raise ValueError("completed replay changed the model request log")


def probe_oracles(directory, name, requests, expected, output, expected_output, after):
    probes = directory / (name + "-oracle-probes")
    probes.mkdir()
    results = {"scope": "copied-artifact oracle probes; not HL semantic mutation kills",
               "rejected": {}}
    write_json(probes / "expected-trace.json", expected)
    (probes / "expected.stdout").write_text(expected_output)
    for field in ("model", "effort"):
        wrong = json.loads(json.dumps(requests))
        if field == "model":
            wrong[0]["model"] = requests[0]["model"] + "-wrong-oracle"
        else:
            effort = requests[0]["reasoning"]["effort"]
            wrong[0]["reasoning"]["effort"] = "high" if effort != "high" else "low"
        write_json(probes / ("wrong-" + field + ".json"), wrong)
        try:
            verify_trace(wrong, expected)
        except ValueError as error:
            results["rejected"]["wrong-" + field] = str(error)
        else:
            raise AssertionError(f"fixed trace oracle accepted wrong {field}")
    wrong_output = output + "wrong-final-response\n"
    (probes / "wrong-final-response.stdout").write_text(wrong_output)
    try:
        verify_output(wrong_output, expected_output)
    except ValueError as error:
        results["rejected"]["wrong-final-response"] = str(error)
    else:
        raise AssertionError("fixed output oracle accepted wrong final response")
    wrong_replay = json.loads(json.dumps(after))
    wrong_replay.append(json.loads(json.dumps(requests[-1])))
    write_json(probes / "replay-before.json", requests)
    write_json(probes / "replay-extra-request.json", wrong_replay)
    try:
        verify_replay(requests, wrong_replay)
    except ValueError as error:
        results["rejected"]["replay-extra-request"] = str(error)
    else:
        raise AssertionError("replay oracle accepted an extra model request")
    write_json(probes / "results.json", results)
    return results


def private_environment(directory):
    home = directory / "home"
    codex = home / ".codex"
    codex.mkdir(parents=True)
    temporary = directory / "tmp"
    temporary.mkdir()
    return {"PATH": os.defpath, "HOME": str(home), "CODEX_HOME": str(codex),
            "TMPDIR": str(temporary), "SHELL": "/bin/bash", "LANG": "C", "LC_ALL": "C",
            "OPENAI_API_KEY": "native-cascade-fake-key", "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1"}


def start_mock(args, directory, environment):
    port = directory / "port"
    log = (directory / "mock.stderr").open("w")
    mock_environment = dict(environment, MOCK_REQUEST_LOG=str(directory / "requests.jsonl"))
    process = subprocess.Popen([str(args.mock), str(port), str(directory / "script.json"), "0"],
                               env=mock_environment, cwd=directory, stdout=log, stderr=log)
    try:
        for _ in range(PORT_POLLS):
            if port.exists():
                value = port.read_text()
                if not value.isdecimal() or not 0 < int(value) < 65536:
                    raise ValueError("fake published an invalid TCP port")
                return process, log, f"http://127.0.0.1:{value}"
            if process.poll() is not None:
                raise ValueError("fake exited before publishing its port")
            time.sleep(PORT_POLL_SECONDS)
        raise ValueError("fake exhausted the inherited codex-drill port-poll bound")
    except BaseException:
        stop_mock(process, log, args.timeout_seconds)
        raise


def stop_mock(process, log, timeout):
    try:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=timeout)
    finally:
        log.close()


def host_command(args, directory, case, phase, endpoint):
    instruction = directory / (phase["input"].replace(" ", "-") + ".md")
    instruction.write_text(phase["input"] + "\n")
    command = [str(args.host), "run", "--module-dir", str(args.module_dir),
               "--journal", str(directory / "journal"), "--cwd", str(directory / "ws"),
               "--instruction", str(instruction), "--harness", "codex", "--model",
               phase.get("model", CHEAP), "--escalate-model", TARGET,
               "--reviewer-relay", endpoint + "/v1/responses", "--max-turns", str(args.rounds)]
    checks = phase.get("checks", case["checks"])
    effort = phase.get("effort", case["effort"])
    if checks is not None:
        command += ["--finish-checks", str(checks)]
    if effort is not None:
        command += ["--effort", effort]
    return command


def invoke(args, directory, name, command, environment):
    write_json(directory / (name + ".command.json"), command)
    with (directory / (name + ".stdout")).open("w") as out:
        with (directory / (name + ".stderr")).open("w") as error:
            ran = subprocess.run(command, cwd=directory / "ws", env=environment,
                                 stdout=out, stderr=error, timeout=args.timeout_seconds)
    if ran.returncode:
        raise ValueError(f"host exited {ran.returncode}; see {directory / (name + '.stderr')}")
    usage = json.loads(read_bounded(directory / "journal/usage.json", args.evidence_bytes_max))
    if usage["finish"] != "completed":
        raise ValueError(f"host did not complete: {usage['finish']}")
    return read_bounded(directory / (name + ".stdout"), args.evidence_bytes_max)


def run_case(args, case):
    directory = args.out / case["name"]
    directory.mkdir()
    (directory / "ws").mkdir()
    write_json(directory / "script.json", case["script"])
    environment = private_environment(directory)
    process, log, endpoint = start_mock(args, directory, environment)
    environment["OPENAI_BASE_URL"] = endpoint
    observed = []
    expected = []
    oracle_probes = []
    try:
        for index, phase in enumerate(case["phases"]):
            command = host_command(args, directory, case, phase, endpoint)
            name = f"phase-{index}"
            output = invoke(args, directory, name, command, environment)
            verify_output(output, phase["output"])
            expected += phase["expected"]
            requests = requests_at(directory / "requests.jsonl", args.evidence_bytes_max)
            observed = verify_trace(requests, expected)
            configured = json.loads((directory / "journal/configure.json").read_text())
            count = phase.get("checks", case["checks"])
            if configured["finish_checks"] != str(2 if count is None else count):
                raise ValueError("entry did not preserve finish-check configuration")
            replay = invoke(args, directory, name + "-replay", command, environment)
            after = requests_at(directory / "requests.jsonl", args.evidence_bytes_max)
            verify_replay(requests, after)
            verify_output(replay, phase["output"])
            oracle_probes.append(probe_oracles(directory, name, requests, expected,
                                               output, phase["output"], after))
        if "mock-responses: 400" in read_bounded(directory / "mock.stderr", args.evidence_bytes_max):
            raise ValueError("fake rejected an outgoing request")
        result = {"name": case["name"], "observed_requests": observed,
                  "completed_replays": len(case["phases"]), "oracle_probes": oracle_probes,
                  "reopen_scope": "clean process reopen; not mid-flight crash recovery"}
        write_json(directory / "observed.json", result)
        return result
    finally:
        stop_mock(process, log, args.timeout_seconds)


def parse_arguments():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-local", action="store_true")
    parser.add_argument("--host", type=pathlib.Path)
    parser.add_argument("--mock", type=pathlib.Path)
    parser.add_argument("--module-dir", type=pathlib.Path)
    parser.add_argument("--out", type=pathlib.Path)
    parser.add_argument("--timeout-seconds", type=float)
    parser.add_argument("--rounds", type=int, default=16)
    parser.add_argument("--evidence-bytes-max", type=int, default=16777216)
    args = parser.parse_args()
    if args.rounds <= 0 or args.evidence_bytes_max <= 0:
        parser.error("rounds and evidence byte policy must be positive")
    if args.run_local:
        for name in ("host", "mock", "module_dir", "out", "timeout_seconds"):
            if getattr(args, name) is None:
                parser.error(f"--run-local requires --{name.replace('_', '-')}")
        if not math.isfinite(args.timeout_seconds) or args.timeout_seconds <= 0:
            parser.error("--timeout-seconds must be finite and positive")
        for name in ("host", "mock", "module_dir", "out"):
            setattr(args, name, getattr(args, name).resolve())
        for path in (args.host, args.mock, args.module_dir / "entry.wasm",
                     args.module_dir / "codex_agent.wasm"):
            if not path.is_file():
                parser.error(f"required prebuilt artifact is absent: {path}")
        if args.out.exists():
            parser.error("--out must be new; evidence is never reset or overwritten")
        if "'" in str(args.out):
            parser.error("--out cannot contain a quote: canonical probe cannot quote it")
    return args


def main():
    args = parse_arguments()
    evidence = {"base": BASE, "source_sha256": source_identity(), "runtime_cases": 0,
                "scope": "source-ready local fake design; no model quality or performance claim",
                "oracle_probe_scope": "copied-artifact trace/output/replay negatives only; not HL semantic kills",
                "limits": ["prebuilt artifact provenance is caller-supplied, not independently established",
                           "no mid-flight crash, interruption, or unknown-outcome recovery coverage",
                           "outgoing body fields demonstrate compose effects, not internal call ordering"]}
    cases = scenarios()
    if not args.run_local:
        evidence["planned_cases"] = cases
        print(json.dumps(evidence, indent=2, sort_keys=True))
        return
    args.out.mkdir(parents=True)
    artifacts = {"host": args.host, "mock": args.mock,
                 "entry": args.module_dir / "entry.wasm", "codex_agent": args.module_dir / "codex_agent.wasm"}
    evidence["artifacts_sha256"] = {name: digest(path) for name, path in artifacts.items()}
    write_json(args.out / "plan.json", dict(evidence, planned_cases=cases))
    evidence["observed_cases"] = []
    try:
        for case in cases:
            evidence["observed_cases"].append(run_case(args, case))
            evidence["runtime_cases"] += 1
    except BaseException as error:
        evidence["failure"] = str(error)
        write_json(args.out / "evidence.json", evidence)
        raise
    evidence["scope"] = "scripted local fake observations only; no model quality or performance claim"
    write_json(args.out / "evidence.json", evidence)
    print(json.dumps(evidence, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
