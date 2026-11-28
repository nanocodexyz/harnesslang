import argparse
import hashlib
import itertools
import json
import struct
from dataclasses import dataclass
from pathlib import Path

FLAT_BYTES_MAX = 4194304
MODULE_BYTES_MAX = 4194304
ITEMS_MAX = 65536
LOCALS_MAX = 65536
LEB_BYTES_MAX = 10
U32_MAX = (1 << 32) - 1
U64_MAX = (1 << 64) - 1
I64_MIN = -(1 << 63)
I64_MAX = (1 << 63) - 1
I32 = 0x7F
I64 = 0x7E
END = b"\x0b"
BOUNDARIES = (127, 128, 16383, 16384)


@dataclass(frozen=True)
class Module:
    types: tuple = ()
    imports: tuple = ()
    functions: tuple = ()
    memory: int | None = None
    globals: tuple = ()
    exports: tuple = ()
    data: tuple = ()


def require(holds, message):
    if not holds:
        raise ValueError(message)


def word(value):
    require(0 <= value <= U32_MAX, "flat word outside u32")
    return struct.pack("<I", value)


def blob(value):
    return word(len(value)) + value


def unsigned(value):
    require(0 <= value <= U64_MAX, "unsigned value outside u64")
    out = bytearray()
    for _ in range(LEB_BYTES_MAX):
        value, digit = divmod(value, 128)
        out.append(digit | (128 if value else 0))
        if not value:
            return bytes(out)
    raise ValueError("bound(leb_bytes_max)")


def signed(value):
    require(I64_MIN <= value <= I64_MAX, "signed value outside i64")
    out = bytearray()
    for _ in range(LEB_BYTES_MAX):
        value, digit = divmod(value, 128)
        done = (value == 0 and digit < 64) or (value == -1 and digit >= 64)
        out.append(digit | (0 if done else 128))
        if done:
            return bytes(out)
    raise ValueError("bound(leb_bytes_max)")


def i32_signed(value):
    return ((value + (1 << 31)) % (1 << 32)) - (1 << 31)


def vector(values):
    return unsigned(len(values)) + b"".join(values)


def name(value):
    raw = value.encode("utf-8")
    return unsigned(len(raw)) + raw


def validate(module):
    for entries in (module.types, module.imports, module.functions, module.globals,
                    module.exports, module.data):
        require(len(entries) <= ITEMS_MAX, "bound(items_max)")
    for params, results in module.types:
        require(all(kind in (I32, I64) for kind in params + results), "value type")
    for _, _, type_id in module.imports:
        require(0 <= type_id < len(module.types), "import type index")
    for type_id, locals_, body in module.functions:
        require(0 <= type_id < len(module.types), "function type index")
        require(len(locals_) <= LOCALS_MAX, "bound(locals_max)")
        require(all(kind in (I32, I64) for kind in locals_), "local type")
        require(body.endswith(END), "function body end")
    for kind, mutable, value in module.globals:
        require(kind in (I32, I64) and type(mutable) is bool, "global type")
        require(I64_MIN <= value <= I64_MAX, "global value")
    if module.memory is not None:
        require(0 <= module.memory <= 65536, "memory pages")
    export_limits = {0: len(module.imports) + len(module.functions),
                     2: int(module.memory is not None), 3: len(module.globals)}
    export_names = [value[0] for value in module.exports]
    require(len(set(export_names)) == len(export_names), "duplicate export name")
    for _, kind, index in module.exports:
        require(kind in export_limits, "export kind")
        require(0 <= index < export_limits[kind], "export index")
    for offset, value in module.data:
        require(module.memory is not None, "data requires memory")
        require(0 <= offset <= U32_MAX, "data offset")
        require(offset + len(value) <= module.memory * 65536, "data memory range")


def flat(module):
    validate(module)
    parts = [word(len(module.types))]
    parts.extend(blob(bytes(params)) + blob(bytes(results))
                 for params, results in module.types)
    parts.append(word(len(module.imports)))
    parts.extend(blob(space.encode("utf-8")) + blob(field.encode("utf-8")) + word(index)
                 for space, field, index in module.imports)
    parts.append(word(len(module.functions)))
    parts.extend(word(type_id) + blob(bytes(locals_)) + blob(body)
                 for type_id, locals_, body in module.functions)
    parts.append(word(int(module.memory is not None)) + word(module.memory or 0))
    parts.append(word(len(module.globals)))
    parts.extend(bytes((kind, int(mutable))) + struct.pack("<q", value)
                 for kind, mutable, value in module.globals)
    parts.append(word(len(module.exports)))
    parts.extend(blob(field.encode("utf-8")) + bytes((kind,)) + word(index)
                 for field, kind, index in module.exports)
    parts.append(word(len(module.data)))
    parts.extend(word(offset) + blob(value) for offset, value in module.data)
    result = b"".join(parts)
    require(len(result) <= FLAT_BYTES_MAX, "bound(flat_bytes_max)")
    return result


def function_code(locals_, body):
    groups = tuple(unsigned(len(tuple(run))) + bytes((kind,))
                   for kind, run in itertools.groupby(locals_))
    raw = vector(groups) + body
    return unsigned(len(raw)) + raw


def wasm(module):
    validate(module)
    sections = [(1, vector(tuple(b"\x60" + vector(tuple(bytes((kind,)) for kind in params))
                                  + vector(tuple(bytes((kind,)) for kind in results))
                                  for params, results in module.types))),
                (2, vector(tuple(name(space) + name(field) + b"\x00" + unsigned(index)
                                 for space, field, index in module.imports))),
                (3, vector(tuple(unsigned(type_id) for type_id, _, _ in module.functions)))]
    if module.memory is not None:
        sections.append((5, b"\x01\x00" + unsigned(module.memory)))
    sections.extend(((6, vector(tuple(bytes((kind, int(mutable), 0x41 if kind == I32 else 0x42))
                                     + signed(i32_signed(value) if kind == I32 else value) + END
                                     for kind, mutable, value in module.globals))),
                     (7, vector(tuple(name(field) + bytes((kind,)) + unsigned(index)
                                      for field, kind, index in module.exports))),
                     (10, vector(tuple(function_code(locals_, body)
                                       for _, locals_, body in module.functions))),
                     (11, vector(tuple(b"\x00\x41" + signed(i32_signed(offset)) + END
                                       + unsigned(len(value)) + value
                                       for offset, value in module.data)))))
    result = b"\x00asm\x01\x00\x00\x00" + b"".join(
        bytes((kind,)) + unsigned(len(body)) + body for kind, body in sections)
    require(len(result) <= MODULE_BYTES_MAX, "bound(module_bytes_max)")
    return result


def models():
    yield "minimal", Module(), ("empty sections", "no memory", "section ordering")
    yield "memory-zero", Module(memory=0), ("present zero-page memory",)
    yield "empty-function", Module(types=(((), ()),), functions=((0, (), END),)), (
        "zero locals", "empty function body")
    for size in BOUNDARIES:
        module = Module(types=(((), ()),) * (size + 1),
                        imports=(("env", "n" * size, size),),
                        functions=((size, (I32,) * size, END),), memory=size,
                        exports=(("run", 0, 1), ("memory", 2, 0)),
                        data=((size, bytes(range(256)) * (size // 256)
                               + bytes(range(size % 256))),))
        yield f"unsigned-{size}", module, (
            f"unsigned LEB {size}", "type index", "UTF-8 name length", "local run length",
            "memory minimum", "data length", "type vector count")
        body = b"\x01" * (size - 2) + END
        yield f"body-size-{size}", Module(types=(((), ()),), functions=((0, (), body),)), (
            f"code body size {size}", "NOP preservation")
    edges = (0, 1, 63, 64, 127, 128, 8191, 8192, 16383, 16384,
             -1, -64, -65, -128, -129, -8192, -8193, -16384, -16385,
             -(1 << 31), (1 << 31) - 1)
    globals_ = tuple((kind, bool(index % 2), value)
                     for kind in (I32, I64) for index, value in enumerate(edges))
    globals_ += tuple((I32, False, value) for value in (
        (1 << 31), (1 << 32) - 1, (1 << 32), 0x12345678FFFFFFFF, I64_MIN, I64_MAX))
    globals_ += ((I64, False, I64_MIN), (I64, True, I64_MAX))
    yield "signed-globals", Module(globals=globals_, exports=(("first", 3, 0),)), (
        "signed LEB boundaries", "i32 truncation and sign extension", "i64 extremes",
        "global mutability", "global export kind")
    locals_ = (I32, I32, I64, I64, I32, I64, I64, I64, I32)
    yield "locals-contiguous", Module(types=(((), ()),), functions=((0, locals_, END),)), (
        "contiguous locals grouping", "nonadjacent same type stays separate", "locals order")
    yield "locals-alternating", Module(types=(((), ()),), functions=(
        (0, (I32, I64) * 64, END),)), ("128 local groups", "group-count LEB")
    yield "all-sections", Module(
        types=(((I32, I64), (I64,)), ((), ())),
        imports=(("environment", "work", 1),),
        functions=((0, (I32, I64, I32), b"\x20\x01\x0b"), (1, (), END)),
        memory=1, globals=((I32, True, -65), (I64, False, I64_MIN)),
        exports=(("calculate", 0, 1), ("mémoire", 2, 0), ("global", 3, 1)),
        data=((0, b""), (1, bytes(range(256))), (512, b"\x00\xff\x80\xc0\xaf\x00"))), (
            "section ordering", "all export kinds", "UTF-8 names", "multiple functions",
            "mixed signatures", "empty data", "arbitrary binary data", "data offsets")
    yield "data-offset-sign", Module(memory=65536, data=(
        (0x7FFFFFFF, b""), (0x80000000, b""), (0xFFFFFFFF, b""))), (
            "data offset i32 sign extension", "u32 maximum data offset")


def self_check():
    for value, encoded in ((0, "00"), (127, "7f"), (128, "8001"),
                           (16383, "ff7f"), (16384, "808001"),
                           (U64_MAX, "ffffffffffffffffff01")):
        require(unsigned(value).hex() == encoded, "unsigned anchor")
    for value, encoded in ((0, "00"), (63, "3f"), (64, "c000"), (-1, "7f"),
                           (-64, "40"), (-65, "bf7f"),
                           (I64_MIN, "8080808080808080807f"),
                           (I64_MAX, "ffffffffffffffffff00")):
        require(signed(value).hex() == encoded, "signed anchor")
    require(flat(Module()) == bytes(32), "minimal flat anchor")
    require(wasm(Module()).hex() ==
            "0061736d010000000101000201000301000601000701000a01000b0100",
            "minimal wasm anchor")
    require(function_code((I32, I32, I64, I32), END).hex() == "0803027f017e017f0b",
            "locals grouping anchor")
    require(i32_signed(0x12345678FFFFFFFF) == -1, "i32 low-word anchor")


def write_fixture(directory, fixture_name, raw, expected, coverage, source=None):
    require(len(raw) <= FLAT_BYTES_MAX, "bound(flat_bytes_max)")
    flat_name = f"{fixture_name}.flat"
    wasm_name = f"{fixture_name}.wasm" if expected is not None else None
    (directory / flat_name).write_bytes(raw)
    if expected is not None:
        require(len(expected) <= MODULE_BYTES_MAX, "bound(module_bytes_max)")
        (directory / wasm_name).write_bytes(expected)
    return {"name": fixture_name, "flat": flat_name, "wasm": wasm_name,
            "expected": "bytes" if expected is not None else "trap",
            "expected_trap": None if expected is not None else "index",
            "flat_bytes": len(raw), "module_bytes": None if expected is None else len(expected),
            "flat_sha256": hashlib.sha256(raw).hexdigest(),
            "module_sha256": None if expected is None else hashlib.sha256(expected).hexdigest(),
            "coverage": list(coverage), "truncated_from": source}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", nargs="?", type=Path, default=Path("output/encoder-fixtures"))
    args = parser.parse_args()
    self_check()
    args.output.mkdir(parents=True, exist_ok=True)
    fixtures = []
    generated = {}
    for fixture_name, module, coverage in models():
        raw, expected = flat(module), wasm(module)
        require(fixture_name not in generated, "duplicate fixture name")
        generated[fixture_name] = raw
        fixtures.append(write_fixture(args.output, fixture_name, raw, expected, coverage))
    for length in (0, 1, 3, 4, 7, 8, 11, 12, 15, 16, 19, 20, 23, 24, 27, 28, 31):
        raw = generated["minimal"][:length]
        fixtures.append(write_fixture(args.output, f"truncated-minimal-{length}", raw, None,
                                      ("truncated flat header",), "minimal"))
    for source in ("all-sections", "signed-globals", "empty-function", "unsigned-128"):
        raw = generated[source][:-1]
        fixtures.append(write_fixture(args.output, f"truncated-tail-{source}", raw, None,
                                      ("truncated final flat data count or payload",), source))
    manifest = {"version": 1, "flat_bytes_max": FLAT_BYTES_MAX,
                "module_bytes_max": MODULE_BYTES_MAX, "fixtures": fixtures}
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    valid = sum(fixture["expected"] == "bytes" for fixture in fixtures)
    print(f"encoder-fixtures: {valid} exact-byte fixtures, {len(fixtures) - valid} index-trap fixtures")


if __name__ == "__main__":
    main()
