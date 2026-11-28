import argparse
import contextlib
import hashlib
import json
from pathlib import Path
import sqlite3

SQLITE_HEADER_BYTES = 100
SQLITE_JOURNAL_MODE_OFFSET = 18
SQLITE_DELETE_MODE = b'\x01\x01'
REQUEST_STATES = ('active', 'settled', 'unknown')
CHECKPOINT_STAGES = ('prepared', 'agent', 'verifier', 'completed')


class InventoryError(ValueError):
    pass


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise InventoryError('duplicate JSON key: ' + key)
        value[key] = item
    return value


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def read_object(path):
    try:
        raw = path.read_bytes()
        value = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(value, dict):
            raise InventoryError('expected JSON object')
        digest(value)
        return {'status': 'present', 'value': value, 'file_sha256': hashlib.sha256(raw).hexdigest()}
    except (OSError, ValueError, RecursionError) as error:
        return {'status': 'unknown', 'value': None, 'reason': str(error)}


def row_inventory(directory):
    if not directory.is_dir():
        return {'status': 'unknown', 'entries': None, 'results': None,
                'checkpoint_stages': None, 'outcomes': None}
    entries = sorted(directory.iterdir())
    stages, outcomes, issues = {}, {}, []
    results = infrastructure = 0
    for entry in entries:
        if not entry.is_dir():
            issues.append('non-directory row entry: ' + entry.name)
            continue
        infrastructure += int((entry / 'infrastructure.json').is_file())
        for filename, field, counts, allowed in (
                ('checkpoint.json', 'stage', stages, CHECKPOINT_STAGES),
                ('result.json', 'outcome', outcomes, ('passed', 'failed', 'errored'))):
            path = entry / filename
            if not path.exists():
                continue
            results += int(filename == 'result.json')
            evidence = read_object(path)
            value = (evidence['value'] or {}).get(field)
            if not isinstance(value, str) or value not in allowed:
                issues.append('unknown ' + field + ': ' + entry.name)
                continue
            counts[value] = counts.get(value, 0) + 1
    return {'status': 'observed', 'entries': len(entries), 'results': results,
            'infrastructure_files': infrastructure, 'checkpoint_stages': stages,
            'outcomes': outcomes, 'issues': issues}


def campaign_inventory(directory):
    manifest = read_object(directory / 'campaign.json')
    copied_policy = read_object(directory / 'budget-policy.json')
    result = {'path': str(directory), 'status': manifest['status'],
              'manifest_file_sha256': manifest.get('file_sha256'),
              'identity_sha256': None, 'planned_rows': None,
              'rows': row_inventory(directory / 'rows'), 'policy': copied_policy,
              'policy_matches_campaign': None}
    if manifest['status'] != 'present':
        result['reason'] = manifest['reason']
        return result
    value = manifest['value']
    identity = value.get('identity')
    if not isinstance(identity, dict) or value.get('schema') != 1:
        result.update(status='unknown', reason='unsupported campaign schema')
        return result
    result['identity_sha256'] = digest(identity)
    result['reporting_rules'] = identity.get('reporting_rules')
    matrix = identity.get('matrix')
    if isinstance(matrix, list) and all(isinstance(item, str) for item in matrix):
        result['planned_rows'] = len(matrix)
    parameters = identity.get('parameters')
    policy = parameters.get('budget') if isinstance(parameters, dict) else None
    if isinstance(policy, dict):
        result['policy'] = {'status': 'present', 'value': policy, 'source': 'campaign.json'}
        if copied_policy['status'] == 'present':
            result['policy_matches_campaign'] = copied_policy['value'] == policy
    return result


def policy_pin(policy):
    if not isinstance(policy, dict):
        return None
    pins = policy.get('_pins')
    if not isinstance(pins, dict) or not all(key in pins for key in ('reporting_rules', 'rates_nanousd')):
        return None
    return digest({'policy': policy, 'reporting_rules': pins['reporting_rules'],
                   'rates_nanousd': pins['rates_nanousd']})


def request_inventory(database):
    counts = dict.fromkeys(REQUEST_STATES, 0)
    reservations = []
    settled = reserved = 0
    rows = database.execute('SELECT id, incarnation, reserve, state, cost FROM requests ORDER BY id')
    for request_id, incarnation, reserve, state, cost in rows:
        if not isinstance(request_id, str) or not request_id or not isinstance(incarnation, str):
            raise InventoryError('invalid request identity')
        if type(reserve) is not int or reserve <= 0 or state not in REQUEST_STATES:
            raise InventoryError('invalid reservation or request state')
        counts[state] += 1
        if state == 'settled':
            if type(cost) is not int or cost < 0 or cost > reserve:
                raise InventoryError('invalid settled cost')
            settled += cost
        else:
            if cost is not None:
                raise InventoryError('unresolved request has a cost')
            reserved += reserve
            reservations.append({'id': request_id, 'incarnation': incarnation,
                                 'state': state, 'reserve_nanousd': reserve})
    unresolved = counts['active'] + counts['unknown']
    return {'requests': sum(counts.values()), 'request_states': counts,
            'settled_nanousd': settled, 'reserved_nanousd': reserved,
            'reservations': reservations, 'unknown_cost_requests': unresolved,
            'unknown_cost_nanousd': None if unresolved else 0}


def ledger_snapshot(path):
    with path.open('rb') as handle:
        header = handle.read(SQLITE_HEADER_BYTES)
    if len(header) != SQLITE_HEADER_BYTES or not header.startswith(b'SQLite format 3\x00'):
        raise InventoryError('invalid SQLite header')
    if header[SQLITE_JOURNAL_MODE_OFFSET:SQLITE_JOURNAL_MODE_OFFSET + 2] != SQLITE_DELETE_MODE:
        raise InventoryError('only rollback-mode ledgers can be inspected without SQLite sidecar writes')
    if any(Path(str(path) + suffix).exists() for suffix in ('-journal', '-wal', '-shm')):
        raise InventoryError('ledger has journal sidecars; leave recovery to its original owner')
    with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as database:
        database.execute('PRAGMA query_only=ON')
        database.execute('PRAGMA trusted_schema=OFF')
        database.execute('BEGIN')
        settings = database.execute('SELECT id, pin, cap, halt FROM settings ORDER BY id').fetchall()
        if len(settings) != 1 or settings[0][0] != 1:
            raise InventoryError('invalid ledger settings')
        _, pin, cap, halt = settings[0]
        if not isinstance(pin, str) or len(pin) != 64 or any(char not in '0123456789abcdef' for char in pin):
            raise InventoryError('invalid ledger policy pin')
        if type(cap) is not int or cap <= 0 or (halt is not None and not isinstance(halt, str)):
            raise InventoryError('invalid ledger cap or halt')
        result = request_inventory(database)
        if result['settled_nanousd'] + result['reserved_nanousd'] > cap:
            raise InventoryError('ledger exceeds persisted cap')
        result.update(status='present', policy_sha256=pin, cap_nanousd=cap, halt=halt)
        return result


def ledger_inventory(path, policy):
    result = {'path': str(path) if path is not None else None, 'status': 'unknown',
              'cap_nanousd': None, 'settled_nanousd': None, 'reserved_nanousd': None,
              'requests': None, 'reservations': None, 'unknown_cost_requests': None,
              'unknown_cost_nanousd': None, 'policy_matches_ledger': None,
              'authorized_remaining_nanousd': None,
              'cost_basis': 'persisted list-price-equivalent nanoUSD; receipt usage not revalidated'}
    if path is None:
        result['reason'] = 'no persisted ledger path'
        return result
    try:
        result.update(ledger_snapshot(path))
        expected = policy_pin(policy)
        if expected is not None:
            result['policy_matches_ledger'] = expected == result['policy_sha256']
    except (OSError, sqlite3.Error, InventoryError) as error:
        result['reason'] = str(error)
    return result


def inventory(directory, ledger=None):
    directory = Path(directory).absolute()
    try:
        campaign = campaign_inventory(directory)
    except OSError as error:
        campaign = {'path': str(directory), 'status': 'unknown', 'reason': str(error),
                    'policy': {'status': 'unknown', 'value': None}}
    policy = campaign['policy']['value']
    persisted_path = policy.get('ledger_path') if isinstance(policy, dict) else None
    selected = ledger if ledger is not None else persisted_path
    invalid_path = ledger is None and selected is not None and (
        not isinstance(selected, str) or not Path(selected).is_absolute())
    path = Path(selected).absolute() if not invalid_path and isinstance(selected, (str, Path)) and selected else None
    budget = ledger_inventory(path, policy)
    if invalid_path:
        budget['reason'] = 'persisted ledger_path must be absolute'
    budget['path_matches_policy'] = str(path) == persisted_path if path is not None and persisted_path else None
    return {'schema_version': 'recovery-inventory-v1', 'campaign': campaign, 'budget': budget,
            'can_resume': False, 'admission': 'not assessed; inventory never authorizes dispatch',
            'evidence_scope': 'intended for quiescent persisted evidence; SQLite read transaction is not concurrency or frozen-backup proof; request/response logs and receipts not inspected'}


def main():
    parser = argparse.ArgumentParser(description='Read persisted campaign evidence and an existing budget ledger without recovery writes or budget admission.')
    parser.add_argument('campaign', type=Path)
    parser.add_argument('--ledger', type=Path, help='existing shared ledger; defaults only to its persisted policy path')
    args = parser.parse_args()
    print(json.dumps(inventory(args.campaign, args.ledger), sort_keys=True, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
