import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

import budget
import recovery

MODEL = 'gpt-6-luna'
REQUEST_PATH = '/v1/responses'
BODY = json.dumps({'model': MODEL, 'input': 'offline fixture', 'max_output_tokens': 100}).encode()


def write(path, value):
    path.write_text(json.dumps(value, sort_keys=True))


def tree(directory):
    result = {}
    for path in sorted(directory.rglob('*')):
        metadata = path.stat()
        result[str(path.relative_to(directory))] = (
            path.read_bytes() if path.is_file() else None,
            metadata.st_mtime_ns, metadata.st_mode)
    return result


def inspect_cli(campaign, ledger=None):
    command = [sys.executable, '-B', str(Path(recovery.__file__).absolute()), str(campaign)]
    if ledger is not None:
        command.extend(['--ledger', str(ledger)])
    completed = subprocess.run(command, check=True, capture_output=True, text=True)
    result = json.loads(completed.stdout)
    assert result['schema_version'] == 'recovery-inventory-v1'
    assert result['can_resume'] is False
    assert result['budget']['authorized_remaining_nanousd'] is None
    return result


def configuration(directory):
    source = Path(__file__).absolute()
    evidence = {'source': 'offline recovery fixture, not production evidence',
                'path': str(source), 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}
    bound = {'provider': 'openai', 'context_tokens_max': 1000, 'output_tokens_max': 100,
             'request_bytes_max': 100000, 'output_bound': 'request',
             'context_evidence': evidence, 'output_evidence': evidence}
    policy = {'schema': 1, 'cap_usd': '10', 'requests_max': 1000,
              'ledger_path': str(directory / 'shared.sqlite3'), 'models': {MODEL: bound}}
    path = directory / 'budget-policy.json'
    write(path, policy)
    policy = budget.configuration(path)
    write(path, policy)
    return policy


def receipt():
    return {'request_id': 'settled', 'provider': 'openai', 'path': REQUEST_PATH,
            'request': {'model': MODEL}, 'usage_known': True,
            'usage': {'input_tokens': 100, 'output_tokens': 10, 'cache_read_tokens': 0,
                      'cache_write_tokens': 0, 'cache_write_1h_tokens': 0, 'reasoning_tokens': 5},
            'terminal': {'complete': True, 'identity_matches': True,
                         'provider_response_id': 'offline-response'}}


def missing_evidence(directory):
    empty = directory / 'never-created' / 'campaign'
    ledger = directory / 'never-created' / 'ledger.sqlite3'
    before = tree(directory)
    result = inspect_cli(empty, ledger)
    assert result['campaign']['status'] == 'unknown'
    assert result['campaign']['planned_rows'] is None
    assert result['campaign']['rows']['entries'] is None
    assert result['budget']['status'] == 'unknown'
    assert result['budget']['requests'] is None
    assert result['budget']['unknown_cost_nanousd'] is None
    assert tree(directory) == before
    assert not empty.parent.exists()
    result = recovery.inventory(empty)
    assert result['budget']['path'] is None
    assert tree(directory) == before


def live_fixture(directory):
    campaign = directory / 'campaign'
    campaign.mkdir()
    policy = configuration(campaign)
    rows = campaign / 'rows'
    rows.mkdir()
    for name, stage in (('one', 'completed'), ('two', 'agent'), ('three', 'prepared')):
        row = rows / name
        row.mkdir()
        write(row / 'checkpoint.json', {'stage': stage})
    write(rows / 'one' / 'result.json', {'outcome': 'failed'})
    write(rows / 'two' / 'infrastructure.json', {'accounting_status': 'unknown_after_infrastructure'})
    identity = {'matrix': ['one', 'two', 'three'], 'parameters': {'budget': policy}}
    write(campaign / 'campaign.json', {'schema': 1, 'identity': identity})
    gate = budget.Gate(policy['ledger_path'], policy, 'original-meter')
    before = tree(campaign)
    empty = recovery.inventory(campaign)['budget']
    assert empty['status'] == 'present'
    assert empty['requests'] == 0
    assert empty['unknown_cost_nanousd'] == 0
    assert tree(campaign) == before
    proposed = gate.reserve('settled', 'openai', REQUEST_PATH, BODY)
    gate.finish('settled', receipt())
    before = tree(campaign)
    settled = recovery.inventory(campaign)['budget']
    assert settled['unknown_cost_requests'] == 0
    assert settled['unknown_cost_nanousd'] == 0
    assert settled['settled_nanousd'] == 15000
    assert tree(campaign) == before
    gate.reserve('active', 'openai', REQUEST_PATH, BODY)
    gate.reserve('unknown', 'openai', REQUEST_PATH, BODY)
    gate.abandon('unknown')
    return campaign, policy, proposed['reserve_nanousd']


def existing_ledger(directory):
    campaign, policy, reserve = live_fixture(directory)
    before = tree(directory)
    result = inspect_cli(campaign)
    assert tree(directory) == before
    assert result == recovery.inventory(campaign)
    assert tree(directory) == before
    observed = result['campaign']
    assert observed['planned_rows'] == 3
    assert observed['rows']['entries'] == 3
    assert observed['rows']['results'] == 1
    assert observed['rows']['outcomes'] == {'failed': 1}
    assert observed['rows']['infrastructure_files'] == 1
    assert observed['rows']['checkpoint_stages'] == {'agent': 1, 'completed': 1, 'prepared': 1}
    assert observed['policy']['value'] == policy
    assert observed['policy_matches_campaign'] is True
    ledger = result['budget']
    assert ledger['status'] == 'present'
    assert ledger['policy_matches_ledger'] is True
    assert ledger['path_matches_policy'] is True
    assert ledger['cap_nanousd'] == 10000000000
    assert ledger['settled_nanousd'] == 15000
    assert ledger['reserved_nanousd'] == reserve * 2
    assert ledger['request_states'] == {'settled': 1, 'active': 1, 'unknown': 1}
    assert ledger['unknown_cost_requests'] == 2
    assert ledger['unknown_cost_nanousd'] is None
    assert [item['id'] for item in ledger['reservations']] == ['active', 'unknown']
    assert all(item['reserve_nanousd'] == reserve for item in ledger['reservations'])
    assert 'remaining_nanousd' not in ledger
    assert ledger['halt'] == 'ambiguous dispatch or interrupted persistence'
    return campaign, policy


def historical_snapshot(campaign, policy):
    ledger = Path(policy['ledger_path'])
    ledger.rename(ledger.with_suffix('.retained'))
    write(campaign / 'budget-status.json', {'cap_nanousd': 10000000000,
          'settled_nanousd': 15000, 'remaining_nanousd': 9999985000})
    before = tree(campaign)
    result = recovery.inventory(campaign)
    assert result['budget']['status'] == 'unknown'
    for key in ('cap_nanousd', 'settled_nanousd', 'reserved_nanousd', 'unknown_cost_requests'):
        assert result['budget'][key] is None
    assert tree(campaign) == before
    assert not ledger.exists()


def malformed_and_wal(directory):
    malformed = directory / 'malformed.sqlite3'
    malformed.write_bytes(b'not a database')
    before = tree(directory)
    result = recovery.inventory(directory / 'missing', malformed)
    assert result['budget']['status'] == 'unknown'
    assert tree(directory) == before
    wal = directory / 'wal.sqlite3'
    with sqlite3.connect(wal) as database:
        database.execute('PRAGMA journal_mode=WAL')
        database.execute('CREATE TABLE fixture (value)')
        database.commit()
        before = tree(directory)
        result = recovery.inventory(directory / 'missing', wal)
        assert result['budget']['status'] == 'unknown'
        assert 'sidecar writes' in result['budget']['reason']
        assert tree(directory) == before


def mutations(directory):
    campaign, policy, _ = live_fixture(directory)
    copied = dict(policy, cap_usd='9')
    write(campaign / 'budget-policy.json', copied)
    result = recovery.inventory(campaign)
    assert result['campaign']['policy_matches_campaign'] is False
    assert result['budget']['policy_matches_ledger'] is True
    with sqlite3.connect(policy['ledger_path']) as database:
        database.execute('UPDATE settings SET pin=?', ('f' * 64,))
    before = tree(directory)
    result = recovery.inventory(campaign)
    assert result['budget']['policy_matches_ledger'] is False
    assert tree(directory) == before
    with sqlite3.connect(policy['ledger_path']) as database:
        database.execute("UPDATE requests SET cost=NULL WHERE state='settled'")
    before = tree(directory)
    result = recovery.inventory(campaign)
    assert result['budget']['status'] == 'unknown'
    assert result['budget']['settled_nanousd'] is None
    assert result['budget']['unknown_cost_nanousd'] is None
    assert tree(directory) == before


def torn_and_sidecars(directory):
    campaign, policy, _ = live_fixture(directory)
    ledger = Path(policy['ledger_path'])
    for suffix in ('-journal', '-wal', '-shm'):
        companion = Path(str(ledger) + suffix)
        companion.write_bytes(b'preserve this sidecar')
        before = tree(directory)
        result = inspect_cli(campaign)
        assert result['budget']['status'] == 'unknown'
        assert 'journal sidecars' in result['budget']['reason']
        assert tree(directory) == before
        companion.unlink()
    (campaign / 'campaign.json').write_bytes(b'{"schema":1,"identity":')
    before = tree(directory)
    result = inspect_cli(campaign)
    assert result['campaign']['status'] == 'unknown'
    assert result['campaign']['planned_rows'] is None
    assert tree(directory) == before
    for filename in ('result.json', 'checkpoint.json'):
        (campaign / 'rows' / 'one' / filename).write_bytes(b'{"torn":')
    before = tree(directory)
    result = inspect_cli(campaign)
    assert result['campaign']['rows']['outcomes'] == {}
    assert len(result['campaign']['rows']['issues']) == 2
    assert tree(directory) == before


def main():
    output = Path(__file__).resolve().parent.parent / 'output'
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='recovery-drill-', dir=output) as temporary:
        directory = Path(temporary)
        missing_evidence(directory)
        campaign, policy = existing_ledger(directory)
        historical_snapshot(campaign, policy)
        malformed_and_wal(directory)
        mutation = directory / 'mutation'
        mutation.mkdir()
        mutations(mutation)
        torn = directory / 'torn'
        torn.mkdir()
        torn_and_sidecars(torn)
    print('recovery drill passed: absent paths untouched; existing ledger exact and unchanged; unresolved costs unknown; historical snapshots ignored; policy mismatch detected; malformed cost, torn JSON and sidecars retained without writes')


if __name__ == '__main__':
    main()
