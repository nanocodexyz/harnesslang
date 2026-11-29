import argparse
import ast
import hashlib
import json
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROFILES = {"tiny": 4096, "full": 131072}
ABSENT = 4294967295


def pin(path, raw):
    return {"path": str(path), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def finished(raw):
    values = []
    for line in raw.decode().splitlines():
        status = json.loads(line).get("record", {}).get("status", {}).get("status", {})
        if "finished" in status:
            values.append(status["finished"])
    if len(values) != 1 or values[0].get("outcome") != "completed":
        raise ValueError("candidate must have exactly one completed result")
    result = values[0].get("result")
    if not isinstance(result, str):
        raise ValueError("candidate result is not text")
    return result.encode()


def lexical_expected(raw):
    if not raw.startswith(b"lex_error "):
        return raw, []
    parts = raw.decode("ascii").split(" ")
    if len(parts) != 4:
        raise ValueError("malformed oracle lexical diagnostic")
    path = ROOT / "scripts/bootstrap-program.py"
    captured = path.read_bytes()
    module = ast.parse(captured, filename=str(path))
    functions = [node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "lexical_category"]
    if len(functions) != 1:
        raise ValueError("lexical diagnostic mapping absent or ambiguous")
    namespace = {}
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(path), "exec"), namespace)
    message = bytes.fromhex(parts[3]).decode()
    category = namespace["lexical_category"](message)
    return f"error {parts[1]} {parts[2]} {category}".encode("ascii"), [pin(path, captured)]


def tokens(raw, bound):
    if len(raw) > 2 * (21 * bound + 13):
        raise ValueError("merged token table exceeds two admitted input budgets")
    records, offsets = [], {}
    at = 0
    for _ in range(2 * (bound + 1)):
        if at == len(raw):
            break
        if len(raw) - at < 13:
            raise ValueError("short token header")
        kind = raw[at]
        line, column, size = struct.unpack_from("<III", raw, at + 1)
        if kind not in range(1, 6) or not line or not column or size > len(raw) - at - 13:
            raise ValueError("invalid merged token record")
        payload = raw[at + 13:at + 13 + size]
        if kind == 2 and size != 8 or kind == 5 and size != 0:
            raise ValueError("invalid numeric or End payload")
        offsets[at] = len(records)
        records.append((kind, line, column, payload))
        at += 13 + size
    if at != len(raw) or sum(row[0] == 5 for row in records) != 2:
        raise ValueError("Some must retain exactly the original and generated End records")
    return records, offsets


def type_arena(raw, records, offsets):
    if len(raw) < 8:
        raise ValueError("short type arena")
    count, root = struct.unpack_from("<II", raw)
    if len(raw) != 8 + 21 * count or root >= count:
        raise ValueError("invalid type arena dimensions")
    for node in range(count):
        at = 8 + node * 21
        kind = raw[at]
        line, column, position, name, child = struct.unpack_from("<IIIII", raw, at + 1)
        if kind not in range(1, 7) or position not in offsets:
            raise ValueError("invalid type position reference")
        source = records[offsets[position]]
        if (line, column) != source[1:3]:
            raise ValueError("type position and token position differ")
        if name != ABSENT:
            if name not in offsets or records[offsets[name]][0] != 1:
                raise ValueError("unresolvable named type or capacity")
        if child != ABSENT and child >= node:
            raise ValueError("type child must precede its parent")


def projection(raw, records, offsets, bound):
    if len(raw) > (2 * bound + 2) * 1024:
        raise ValueError("merged AST exceeds composed event budget")
    at, stack = 0, []
    for _ in range(len(raw) // 12):
        if at == len(raw):
            break
        if len(raw) - at < 12:
            raise ValueError("short AST event")
        tag, a, b = struct.unpack_from("<III", raw, at)
        at += 12
        if tag == 1:
            if b != ABSENT and b >= len(records):
                raise ValueError("unresolvable AST position")
            stack.append((1, a))
        elif tag == 2:
            if b or not stack or stack.pop() != (1, a):
                raise ValueError("unbalanced AST node")
        elif tag == 3:
            if a >= len(records) or records[a][0] not in (1, 3) or b not in (0, 1):
                raise ValueError("unresolvable AST name")
            if b and records[a][3] != b"session":
                raise ValueError("invalid session-end name provenance")
        elif tag == 4:
            if a not in (0, 1) or b:
                raise ValueError("invalid option flag")
        elif tag == 5:
            if a or b:
                raise ValueError("invalid vector header")
            stack.append((5, 0))
        elif tag == 6:
            if a or b or not stack or stack.pop() != (5, 0):
                raise ValueError("unbalanced AST vector")
        elif tag == 7:
            if b:
                raise ValueError("invalid scalar reserved word")
        elif tag in (8, 9):
            if b or a > len(raw) - at:
                raise ValueError("invalid embedded arena")
            if tag == 9:
                type_arena(raw[at:at + a], records, offsets)
            at += a
        else:
            raise ValueError("unknown event tag")
    if at != len(raw) or stack or not raw.startswith(struct.pack("<III", 1, 1, ABSENT)):
        raise ValueError("incomplete whole-program projection")


def validate(raw, bound):
    if raw == b"none":
        return "none"
    if raw.startswith(b"some "):
        parts = raw.split(b" ")
        if len(parts) != 3:
            raise ValueError("Some must expose merged tokens and full AST events")
        data, events = (bytes.fromhex(part.decode("ascii")) for part in parts[1:])
        if data.hex().encode() != parts[1] or events.hex().encode() != parts[2]:
            raise ValueError("noncanonical hex transport")
        records, offsets = tokens(data, bound)
        projection(events, records, offsets, bound)
        return "some"
    if raw.startswith(b"bound "):
        return "bound"
    parts = raw.split(b" ")
    if len(parts) == 4 and parts[0] == b"error":
        if not parts[1].isdigit() or not parts[2].isdigit() or not int(parts[1]) or not int(parts[2]):
            raise ValueError("invalid diagnostic position")
        return "error"
    raise ValueError("unrecognized declaration result")


def main():
    parser = argparse.ArgumentParser(description="Compare already-produced real HL and actual Rust declare outputs. Data-only; executes no compiler or runtime.")
    parser.add_argument("--candidate", type=pathlib.Path, required=True)
    parser.add_argument("--candidate-jsonl", action="store_true")
    parser.add_argument("--oracle", type=pathlib.Path, required=True)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    parser.add_argument("--report", type=pathlib.Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        raise ValueError("refusing to overwrite comparison evidence")
    captured_candidate = args.candidate.read_bytes()
    captured_oracle = args.oracle.read_bytes()
    candidate = captured_candidate
    if args.candidate_jsonl:
        candidate = finished(candidate)
    oracle, lexical_inputs = lexical_expected(captured_oracle)
    status = validate(candidate, PROFILES[args.profile])
    if candidate != oracle:
        raise ValueError("actual candidate/oracle declaration outputs differ")
    result = {"kind": "exact connected output comparison", "matched": True, "status": status,
              "profile": args.profile, "candidate": pin(args.candidate, captured_candidate), "oracle": pin(args.oracle, captured_oracle),
              "lexical_transport_inputs": lexical_inputs,
              "candidate_runtime_executed_by_comparator": False,
              "oracle_runtime_executed_by_comparator": False}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print("matched real output bytes: " + status)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, struct.error) as error:
        print("bootstrap-climb-declare-compare: " + str(error), file=sys.stderr)
        sys.exit(1)
