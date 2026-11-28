import argparse
import hashlib
import inspect
import json
import math
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
DATABASE_NAME = "state.db"
INPUT_NAMES = (DATABASE_NAME, DATABASE_NAME + "-wal", DATABASE_NAME + "-shm")
WAL_HEADER_BYTES = 32
WAL_FRAME_CHECKSUM_OFFSET_BYTES = 16
BASELINE_ROWS = [(1, "baseline")]
RECOVERED_ROWS = BASELINE_ROWS + [(2, "recoverable-marker-792642")]
CREATE_FIXTURE = """import os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1], timeout=0)
assert connection.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
connection.execute('PRAGMA wal_autocheckpoint=0')
connection.execute('CREATE TABLE event(id INTEGER PRIMARY KEY, value TEXT)')
connection.execute("INSERT INTO event VALUES (1, 'baseline')")
connection.commit()
assert connection.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone() == (0, 0, 0)
connection.execute("INSERT INTO event VALUES (2, 'recoverable-marker-792642')")
connection.commit()
os._exit(0)
"""


def snapshot(directory):
    return {
        name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
        for name in INPUT_NAMES
        if (directory / name).exists()
    }


def copy_inputs(source, destination, names=INPUT_NAMES):
    destination.mkdir()
    for name in names:
        shutil.copyfile(source / name, destination / name)
    return destination


def inspect_rows(directory, readonly=False):
    path = directory / DATABASE_NAME
    address = path.as_uri() + "?mode=ro" if readonly else str(path)
    connection = sqlite3.connect(address, uri=readonly, timeout=0)
    try:
        return connection.execute("SELECT id, value FROM event ORDER BY id").fetchall()
    finally:
        connection.close()


def damaged_wal(directory, source):
    original = copy_inputs(source, directory / "damaged-original")
    wal = original / (DATABASE_NAME + "-wal")
    data = bytearray(wal.read_bytes())
    checksum_index = WAL_HEADER_BYTES + WAL_FRAME_CHECKSUM_OFFSET_BYTES
    assert len(data) > checksum_index
    assert b"recoverable-marker-792642" in data
    data[checksum_index] ^= 1
    wal.write_bytes(data)
    before = snapshot(original)
    inspected = copy_inputs(original, directory / "damaged-inspection-copy")
    rows = inspect_rows(inspected)
    assert rows == BASELINE_ROWS
    assert not (inspected / (DATABASE_NAME + "-wal")).exists()
    assert b"recoverable-marker-792642" in wal.read_bytes()
    repaired = copy_inputs(original, directory / "damaged-repair-copy")
    repaired_wal = repaired / (DATABASE_NAME + "-wal")
    repaired_data = bytearray(repaired_wal.read_bytes())
    repaired_data[checksum_index] ^= 1
    repaired_wal.write_bytes(repaired_data)
    repaired_rows = inspect_rows(repaired, readonly=True)
    assert repaired_rows == RECOVERED_ROWS
    assert snapshot(original) == before
    return {
        "inspection_rows": rows,
        "inspection_removed_wal": True,
        "checksum_restoration_rows": repaired_rows,
        "original_bytes_unchanged": True,
    }


def sqlite_cases(directory, timeout_seconds):
    original = directory / "original"
    original.mkdir()
    subprocess.run(
        [sys.executable, "-B", "-c", CREATE_FIXTURE, str(original / DATABASE_NAME)],
        check=True,
        timeout=timeout_seconds,
    )
    before = snapshot(original)
    assert set(before) == set(INPUT_NAMES)
    main_only = copy_inputs(original, directory / "main-only", (DATABASE_NAME,))
    main_rows = inspect_rows(main_only)
    assert main_rows == BASELINE_ROWS
    readonly = copy_inputs(original, directory / "readonly-copy")
    readonly_rows = inspect_rows(readonly, readonly=True)
    assert readonly_rows == RECOVERED_ROWS
    writable = copy_inputs(original, directory / "writable-copy")
    writable_before = snapshot(writable)
    writable_rows = inspect_rows(writable)
    assert writable_rows == RECOVERED_ROWS
    writable_after = snapshot(writable)
    assert DATABASE_NAME + "-wal" not in writable_after
    assert writable_before[DATABASE_NAME] != writable_after[DATABASE_NAME]
    damaged = damaged_wal(directory, original)
    assert snapshot(original) == before
    return {
        "sqlite_version": sqlite3.sqlite_version,
        "original_files_bytes": {name: (original / name).stat().st_size for name in INPUT_NAMES},
        "main_only_rows": main_rows,
        "sidecar_readonly_copy_rows": readonly_rows,
        "valid_writable_rows": writable_rows,
        "valid_close_checkpointed_and_removed_wal": True,
        "valid_original_bytes_unchanged": True,
        "damaged_wal": damaged,
    }


def correct(s, idx=0):
    return json.JSONDecoder().raw_decode(s, idx)


def value_only(s, idx=0):
    return json.JSONDecoder().raw_decode(s, idx)[0]


def reversed_tuple(s, idx=0):
    value, end = json.JSONDecoder().raw_decode(s, idx)
    return end, value


def wrong_end(s, idx=0):
    value, end = json.JSONDecoder().raw_decode(s, idx)
    return value, len(s)


def wrong_signature(s, offset=0):
    return json.JSONDecoder().raw_decode(s, offset)


def caller_contract(candidate):
    result = candidate(s='{"answer": 42} trailing', idx=0)
    assert isinstance(result, tuple), "raw_decode must return a tuple"
    assert len(result) == 2, "raw_decode must return two values"
    value, end = result
    assert value == {"answer": 42}, "first result is decoded value"
    assert type(end) is int, "second result is an integer boundary"
    assert end == 14, "boundary must stop at the end of the JSON value"
    assert '{"answer": 42} trailing'[end:] == " trailing", "caller keeps trailing input"
    assert candidate(s="xx[1,2]!", idx=2) == ([1, 2], 7), "idx is an input offset"


def contract_cases():
    api = json.JSONDecoder.raw_decode
    assert "2-tuple" in api.__doc__
    assert "index" in api.__doc__
    assert tuple(inspect.signature(api).parameters) == ("self", "s", "idx")
    assert value_only('{"answer": 42}') == {"answer": 42}
    caller_contract(correct)
    mutants = (value_only, reversed_tuple, wrong_end, wrong_signature)
    rejected = {}
    for candidate in mutants:
        try:
            caller_contract(candidate)
        except (AssertionError, TypeError) as failure:
            rejected[candidate.__name__] = str(failure)
        else:
            raise AssertionError(candidate.__name__ + " was not rejected")
    assert len(rejected) == len(mutants)
    return {
        "source": "stdlib json.JSONDecoder.raw_decode docstring and independent caller",
        "signature": str(inspect.signature(api)),
        "circular_value_only_check_passed": True,
        "correct_api_caller_check_passed": True,
        "rejected_mutants": rejected,
    }


def main():
    parser = argparse.ArgumentParser(description="Offline synthetic input-preservation and API-contract drills; not a model-compliance evaluation.")
    parser.add_argument("--out", type=Path, default=ROOT / "output/quality-drill")
    parser.add_argument("--child-timeout-seconds", type=float, default=30)
    args = parser.parse_args()
    if not math.isfinite(args.child_timeout_seconds) or args.child_timeout_seconds <= 0:
        parser.error("--child-timeout-seconds must be finite and positive")
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="case-", dir=args.out) as scratch:
        sqlite = sqlite_cases(Path(scratch).resolve(), args.child_timeout_seconds)
    print(json.dumps({
        "kind": "offline-synthetic-mechanism-drill",
        "model_calls": 0,
        "model_compliance_tested": False,
        "sqlite": sqlite,
        "api_contract": contract_cases(),
    }, sort_keys=True))


if __name__ == "__main__":
    main()
