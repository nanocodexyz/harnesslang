CAP_OFFSETS = (-1, 0, 1)
SOURCE_BYTES_MAX = 131072
U32_ABSENT = 4294967295


def exact_bytes(source, size):
    remaining = size - len(source.encode("utf8"))
    if remaining < 0:
        raise ValueError("fixture is larger than its requested byte size")
    result = source + " " * remaining
    if len(result.encode("utf8")) != size:
        raise ValueError("fixture byte-size invariant failed")
    return result


def near_cap(n, character):
    prefix, suffix = 'harness h type literal = "', '"'
    width = len(character.encode("utf8"))
    cases = []
    for offset in CAP_OFFSETS:
        size = n + offset
        payload = size - len((prefix + suffix).encode("utf8"))
        if payload < width:
            raise ValueError("profile source policy cannot hold near-cap fixture grammar")
        source = prefix + character * (payload // width) + "x" * (payload % width) + suffix
        case = {"name": f"profile/nearcap-{'ascii' if width == 1 else 'utf8'}-{size}", "source": source}
        if offset > 0:
            case["status"] = "bound"
        else:
            case["status"] = "ok"
        cases.append(case)
    return cases


def fixtures(n):
    if type(n) is not int or not 1 <= n < U32_ABSENT:
        raise ValueError("fixture source policy must be a positive addressable integer")
    cases = near_cap(n, "x") + near_cap(n, "é")
    prefix, suffix, field = "harness h code c { ", "}", "a b "
    fields = (n - len(prefix + suffix)) // len(field)
    if fields < 1:
        raise ValueError("profile source policy cannot hold token-dense fixture grammar")
    source = exact_bytes(prefix + field * fields + suffix, n)
    cases.append({"name": "profile/token-dense-code-fields", "source": source, "status": "ok"})
    prefix, value = 'harness h type t = "x"', ' | "x"'
    values = (n - len(prefix)) // len(value)
    if values < 1:
        raise ValueError("profile source policy cannot hold literal-dense fixture grammar")
    source = exact_bytes(prefix + value * values, n)
    cases.append({"name": "profile/literal-dense-type-values", "source": source, "status": "ok"})
    validate(cases, n)
    return cases


def validate(cases, n):
    if len(cases) != 8 or len({case["name"] for case in cases}) != len(cases):
        raise ValueError("profile fixture inventory differs")
    for case in cases:
        size = len(case["source"].encode("utf8"))
        if size > n + 1:
            raise ValueError("profile fixture exceeds its source-policy-plus-one bound")
        if "nearcap-" in case["name"]:
            if size != int(case["name"].rsplit("-", 1)[1]) or size not in {n - 1, n, n + 1}:
                raise ValueError("near-cap fixture byte-size invariant failed")
        elif size != n:
            raise ValueError("dense fixture does not exactly fit source policy")
        if (case.get("status") == "bound") != (size > n):
            raise ValueError("fixture source-bound classification differs")
    return {"source_bytes_max": n, "fixture_bytes_max": n + 1, "count": len(cases),
            "depth_fixtures": "inherit scripts/bootstrap-program.py depth_fixtures unchanged (includes 63/64/65)",
            "scope": "static construction only; status assertions require actual oracle/parser validation"}
