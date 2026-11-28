import argparse
import hashlib
import json
import pathlib
import re
import selectors
import subprocess
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE = ROOT / "examples/autoresearch.hl"
CHECKS = (("failing", "broken"), ("dst_failing", "dst_broken"), ("tigerstyle_failing", "style_broken"))
SEEDS = (0, 1, 2)
COMMAND_READ_BYTES_MAX = 65536


def block(source, marker):
    start = source.index(marker)
    opening = source.index("{", start)
    depth = 1
    for end in range(opening + 1, len(source)):
        depth += (source[end] == "{") - (source[end] == "}")
        if depth == 0:
            return source[start:end + 1]
    raise ValueError("unclosed fixture block")


def fixture(source, check, mode, remove_gate=False):
    constants = "\n".join(re.findall(r"^const .*$", source, re.MULTILINE))
    constants = constants.replace("const cycles_max: u64 = 6", "const cycles_max: u64 = 1")
    start = source.index("  climb speed")
    opening = source.index("{", start)
    header = source[start:opening]
    if remove_gate:
        metric = dict(CHECKS)[check]
        gate = f"    gate {metric} == 0\n"
        assert header.count(gate) == 1
        header = header.replace(gate, "")
    functions = ['fn bench(subject: text) -> known<u64> { if subject == "baseline" { return ok(2) } return ok(1) }']
    for name, _ in CHECKS:
        parameters = "subject: text, seeds: u64" if name == "dst_failing" else "subject: text"
        value = 'return ok(0)'
        if name == check and mode != "control":
            affected = 'subject == "baseline"' if mode == "baseline" else 'subject == "candidate"'
            result = 'failed("probe")' if mode == "missing" else ('ok(failing_max + 1)' if mode == "maximum" else 'ok(1)')
            value = f"if {affected} {{ return {result} }} return ok(0)"
        if name == "dst_failing":
            value = 'if seeds != dst_seeds_max { return failed("seed policy") } ' + value
        functions.append(f"fn {name}({parameters}) -> known<u64> {{ {value} }}")
    return '\n'.join([
        "harness climb_defaults", constants,
        "type observation = observed(text, climb_end, list<cycle, ledger_max>)",
        "state { revision: text ledger: list<cycle, ledger_max> ended: climb_end }",
        *functions,
        'on prompt() -> observation { let head = "baseline"', header + "{",
        'propose(base) { yield candidate("candidate", "probe") yield cost 1 }',
        block(source, "    measure(subject)"), "}",
        "return observed(revision, ended, ledger)", "}", "",
    ])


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


def run(hl, path, seed, args, variant="observed"):
    call = [hl, "run", path, "--handler", "prompt", "--seed", seed]
    if variant is None:
        call.extend(["--arg", "offline"])
    result = command(call, args).decode()
    finished = []
    for line in result.splitlines():
        row = json.loads(line).get("record", {}).get("status", {}).get("status", {}).get("finished")
        if row is not None:
            if row["outcome"] != "completed":
                raise AssertionError(row)
            finished.append(row["result"])
    assert len(finished) == 1, finished
    observed = finished[0]
    if args.host is not None:
        module = path.with_suffix(".wasm")
        if not module.exists():
            module.write_bytes(command([hl, "emit", "--target", "native-jsonl", path], args))
        native_call = [args.host.resolve(), "run", "--module", module, "--journal", path.parent / f"{path.stem}-{seed}",
                       "--handler", "prompt", "--args", json.dumps({"goal": "offline"} if variant is None else {})]
        native = json.loads(command(native_call, args))
        assert native == observed, (native, observed)
        replay = json.loads(command(native_call, args))
        assert replay == native, (replay, native)
    return observed[variant] if variant else observed


def expect(observed, check, mode):
    revision, ended, ledger = observed
    assert len(ledger) == 1, observed
    row = ledger[0]["cycle"]
    assert len(row) == 14, row
    assert row[:5] == [1, 1, "probe", "baseline", "candidate"], row
    if mode == "control":
        assert (revision, ended) == ("candidate", "cycles"), observed
        assert row[5:] == [10, 5, 5, 5, 11, 11, "kept", "", 0], row
        return
    assert revision == "baseline", observed
    if mode == "baseline":
        assert ended == "breach", observed
        assert row[5:12] == [0, 0, 0, 0, 2, 2, "failed"], row
        assert "baseline fails" in row[12] and dict(CHECKS)[check] in row[12], row
        assert row[13] == 0, row
        return
    assert ended == "cycles", observed
    verdict, gates = ("gated", 1) if mode == "positive" else ("failed", 0)
    assert row[5:12] == [2, 0, 0, 0, 3, 3, verdict], row
    assert row[13] == gates, row
    reason = dict(CHECKS)[check] if mode == "positive" else (
        "a candidate trial gave no score" if mode == "missing" else dict(CHECKS)[check] + " over failing_max")
    assert reason in row[12], row


def lifecycle(source, restore_failed=False, remove_guard=False):
    source = source.replace("const cycles_max: u64 = 6", "const cycles_max: u64 = 1")
    source = re.sub(r"^tool (commit|restore|bench|failing|dst_failing|tigerstyle_failing)\(.*$", "", source, flags=re.MULTILINE)
    assert source.count("match messages(context)") == 1
    source = source.replace("match messages(context)", "match scripted_reply(context)")
    assert re.search(r"\bmessages\s*\(", source) is None
    if remove_guard:
        answer = source.index("answer(words, _) =>")
        stopping = source.index("proposing = false", answer)
        source = source[:stopping] + source[stopping:].replace("proposing = false", "proposing = true", 1)
    restoring = 'if subject == "candidate" { return failed("restore probe") } ' if restore_failed else ""
    helpers = [
        'fn commit(message: text) -> maybe<text> { if message == "baseline" { return ok("baseline") } return ok("candidate") }',
        'fn restore(subject: text) -> known<text> { ' + restoring + 'return ok("") }',
        'fn scripted_reply(entries: list<entry, context_entries_max>) -> known<claude_reply> { return ok(answer("proposal", "")) }',
        'fn bench(subject: text) -> known<u64> { if subject == "baseline" { return ok(2) } return ok(1) }',
        'fn failing(subject: text) -> known<u64> { return ok(0) }',
        'fn dst_failing(subject: text, seeds: u64) -> known<u64> { if seeds != dst_seeds_max { return failed("seed policy") } return ok(0) }',
        'fn tigerstyle_failing(subject: text) -> known<u64> { return ok(0) }',
    ]
    return source + "\n" + "\n".join(helpers) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Offline probes of actual autoresearch metric clauses and measure body; no models or builds.")
    parser.add_argument("--hl", type=pathlib.Path, default=ROOT / "target/release/hl")
    parser.add_argument("--host", type=pathlib.Path)
    parser.add_argument("--command-seconds-max", type=int, default=60)
    parser.add_argument("--command-bytes-max", type=int, default=1048576)
    parser.add_argument("--out", type=pathlib.Path)
    args = parser.parse_args()
    if args.command_seconds_max <= 0 or args.command_bytes_max <= 0:
        parser.error("command policies must be positive")
    if not args.hl.is_file() or (args.host is not None and not args.host.is_file()):
        parser.error("existing compiler/host required; never builds")
    if args.out is None:
        (ROOT / "output").mkdir(exist_ok=True)
        args.out = pathlib.Path(tempfile.mkdtemp(prefix="climb-defaults-", dir=ROOT / "output"))
    else:
        if args.out.exists():
            parser.error("--out must not exist; preserve prior evidence")
        args.out.mkdir(parents=True)
    args.out = args.out.resolve()
    source = SOURCE.read_text()
    cases = [("failing", "control")] + [(name, mode) for name, _ in CHECKS for mode in ("positive", "missing", "maximum", "baseline")]
    records = []
    for check, mode in cases:
        path = args.out / f"{check}-{mode}.hl"
        path.write_text(fixture(source, check, mode))
        for seed in SEEDS:
            observed = run(args.hl.resolve(), path, seed, args)
            expect(observed, check, mode)
            records.append({"check": check, "mode": mode, "seed": seed, "observed": observed})
    mutations = []
    for check, _ in CHECKS:
        path = args.out / f"{check}-gate-removed.hl"
        path.write_text(fixture(source, check, "positive", remove_gate=True))
        observed = run(args.hl.resolve(), path, SEEDS[0], args)
        assert observed[0] == "candidate", observed
        try:
            expect(observed, check, "positive")
        except AssertionError:
            mutations.append(check)
        else:
            raise AssertionError(f"gate-removal mutation survived: {check}")
    lifecycle_records = []
    for restore_failed in (False, True):
        path = args.out / f"lifecycle-{restore_failed}.hl"
        path.write_text(lifecycle(source, restore_failed))
        expected = "could not restore accepted revision: restore probe" if restore_failed else "candidate"
        for seed in SEEDS:
            actual = run(args.hl.resolve(), path, seed, args, variant=None)
            assert actual == expected, actual
            lifecycle_records.append({"restore_failed": restore_failed, "seed": seed, "result": actual})
    path = args.out / "proposal-stop-removed.hl"
    path.write_text(lifecycle(source, remove_guard=True))
    assert run(args.hl.resolve(), path, SEEDS[0], args, variant=None) == "baseline"
    report = {"proposal_stop_mutation_caught": True, "lifecycle_records": lifecycle_records, "profile": "deterministic default gate fixture, not model acceptance", "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
              "seeds": list(SEEDS), "runs": len(records), "compiled_and_replayed_runs": len(records) + len(mutations) + len(lifecycle_records) + 1 if args.host else 0, "gate_removal_mutations_caught": mutations, "records": records}
    (args.out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({key: value for key, value in report.items() if key not in ("records", "lifecycle_records")}, sort_keys=True))


if __name__ == "__main__":
    main()
