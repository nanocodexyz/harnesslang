import argparse
import hashlib
import importlib.util
import json
import pathlib
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_SOURCE_BYTES_MAX = 131072
PROCESS_SECONDS_MAX = 600
ACTIVE_PINS = []
ACTIVE_OUT = None


def load(name):
    path = ROOT / 'scripts' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pin(path, data=None):
    path = path.resolve()
    data = path.read_bytes() if data is None else data
    return {'path': str(path), 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def verify(pins):
    for value in pins:
        if pin(pathlib.Path(value['path'])) != value:
            raise ValueError('input changed: ' + value['path'])


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def run(args, directory, name, command):
    return args.base.FRONT.command(command, directory, name, args.seconds_max)


def compile_oracle(args, policy):
    paths = [ROOT / name for name in ('scripts/bootstrap-program-oracle.rs', 'src/effect.rs',
             'src/syntax/mod.rs', 'src/syntax/ast.rs', 'src/syntax/lexer.rs', 'src/syntax/parser.rs')]
    captured = {path: path.read_bytes() for path in paths}
    pins = [pin(path, data) for path, data in captured.items()]
    text = captured[paths[0]].decode('utf8')
    replacements = {'const SOURCE_BYTES_MAX: usize = 131072;':
                    f'const SOURCE_BYTES_MAX: usize = {policy};',
                    'const OUTPUT_BYTES_MAX: usize = 134218752;':
                    f'const OUTPUT_BYTES_MAX: usize = {(policy + 1) * 1024};',
                    '#[path = "../src/effect.rs"]': f'#[path = "{paths[1]}"]',
                    '#[path = "../src/syntax/mod.rs"]': f'#[path = "{paths[2]}"]'}
    for old, new in replacements.items():
        if text.count(old) != 1:
            raise ValueError('actual oracle adaptation anchor differs: ' + old)
        text = text.replace(old, new)
    source = args.out / 'profile-oracle.rs'
    source.write_text(text)
    pins.append(pin(source))
    command = ['rustc', '--edition=2024', '-O', str(source), '-o', str(args.oracle)]
    verify(pins)
    run(args, args.out, 'oracle-build', command)
    verify(pins)
    pins.append(pin(args.oracle))
    write(args.out / 'oracle-build.json', {'command': command, 'inputs': pins,
          'adaptations': replacements, 'actual_syntax_parse': True})
    return pins


def prepare(args, program, name):
    run(args, args.out, name + '-check', [args.hl, 'check', program])
    run(args, args.out, name + '-prove', [args.hl, 'prove', program])
    module = args.out / (name + '.wasm')
    module.write_bytes(run(args, args.out, name + '-emit',
        [args.hl, 'emit', '--format', 'wasm', '--target', 'native-jsonl', program]))
    return module


def native(args, directory, name, module, source):
    result = directory / (name + '.result')
    run(args, directory, name, [args.host, 'run', '--module', module,
        '--journal', directory / (name + '.journal'), '--cwd', directory, '--handler', 'compile',
        '--args', json.dumps({'input_path': str(source), 'output_path': str(result)})])
    if not result.is_file():
        raise ValueError('native result file absent: ' + str(result))
    return result.read_bytes()


def compare(args, case, index, program, module):
    directory = args.out / 'cases' / str(index)
    directory.mkdir(parents=True)
    source = directory / 'source.hl'
    source.write_bytes(case['source'].encode('utf8'))
    source_pin = pin(source)
    expected = run(args, directory, 'oracle', [args.oracle, source])
    status = args.base.protocol(expected)['status']
    if 'status' in case and case['status'] != status:
        raise ValueError('fixture disagrees with actual Rust: ' + case['name'])
    if 'accepted' in case and case['accepted'] != (status == 'ok'):
        raise ValueError('fixture acceptance disagrees with actual Rust: ' + case['name'])
    comparison = args.base.lexical_expectation(args.base.protocol(expected)) if status == 'lex_error' else expected
    run(args, directory, 'interpreter',
        [args.hl, 'run', program, '--handler', 'source', '--arg-file', source])
    actual = args.base.FRONT.finished(directory / 'interpreter.stdout')
    (directory / 'interpreter.result').write_bytes(actual)
    result = {'name': case['name'], 'input': source_pin, 'oracle_status': status,
              'parser_executed': status not in ('bound', 'lex_error'),
              'interpreter_match': actual == comparison, 'expected': pin(directory / 'oracle.stdout')}
    write(directory / 'result.json', result)
    if not result['interpreter_match']:
        raise ValueError('interpreter AST/diagnostic mismatch: ' + case['name'])
    output = native(args, directory, 'native', module, source)
    result.update(native_match=output == comparison, native_parser_executed=result['parser_executed'])
    result['passed'] = result['interpreter_match'] and result['native_match']
    result['outputs'] = [pin(directory / 'interpreter.result'), pin(directory / 'native.result')]
    verify([source_pin])
    write(directory / 'result.json', result)
    if not result['passed']:
        raise ValueError('native AST/diagnostic mismatch: ' + case['name'])
    return result


def mutants(args, program):
    results = []
    original = program.read_text()
    for index, change in enumerate(args.base.source_mutations()):
        if original.count(change['before']) != 1:
            raise ValueError('mutation anchor differs: ' + change['name'])
        changed = args.out / ('mutated-' + str(index) + '.hl')
        changed.write_text(original.replace(change['before'], change['after']))
        module = prepare(args, changed, 'mutant-' + str(index))
        directory = args.out / 'mutations' / str(index)
        directory.mkdir(parents=True)
        source = directory / 'source.hl'
        source.write_text(change['source'])
        expected = run(args, directory, 'oracle', [args.oracle, source])
        args.base.protocol(expected)
        run(args, directory, 'interpreter', [args.hl, 'run', changed,
            '--handler', 'source', '--arg-file', source])
        actual = args.base.FRONT.finished(directory / 'interpreter.stdout')
        output = native(args, directory, 'native', module, source)
        row = {'name': change['name'], 'preparation_passed': True,
               'interpreter_caught': actual != expected, 'native_caught': output != expected,
               'source': pin(source), 'program': pin(changed), 'module': pin(module)}
        row['passed'] = row['interpreter_caught'] and row['native_caught']
        write(directory / 'result.json', row)
        results.append(row)
        if not row['passed']:
            raise ValueError('actual semantic mutant not caught: ' + change['name'])
    return results


def validate(args, composition, manifest_path, program):
    manifest = json.loads(manifest_path.read_bytes())
    args.builder.verify_manifest(composition, program)
    if manifest != composition:
        raise ValueError('composition manifest changed')
    pins = [dict(value, path=str(ROOT / value['path'])) for value in composition['inputs']]
    verify(pins + [composition['output'], pin(manifest_path)])
    if composition['output'] != pin(program):
        raise ValueError('composition output differs')
    return pins + [pin(manifest_path), pin(program)]



def consistency_cases(args, builder, composition, program):
    builder.verify_manifest(composition, program)
    changes = []
    for field in ('policy', 'input', 'output', 'substitution', 'convergence'):
        altered = json.loads(json.dumps(composition))
        if field == 'policy':
            altered['policy']['source_bytes_max'] -= 1
        elif field == 'input':
            altered['inputs'][0]['sha256'] = '0' * 64
        elif field == 'output':
            altered['output']['sha256'] = '0' * 64
        elif field == 'substitution':
            altered['substitutions'][0]['new'] -= 1
        else:
            altered['convergence']['trace'][-1]['generated_source_bytes'] -= 1
        try:
            builder.verify_manifest(altered, program)
        except ValueError as error:
            changes.append({'name': field, 'rejected': True, 'diagnostic': str(error)})
        else:
            raise ValueError('profile consistency tamper was not rejected: ' + field)
    altered_source = args.out / 'tampered-profile.hl'
    altered_source.write_bytes(program.read_bytes() + b' ')
    altered = json.loads(json.dumps(composition))
    altered['output'] = pin(altered_source)
    try:
        builder.verify_manifest(altered, altered_source)
    except ValueError as error:
        changes.append({'name': 'source', 'rejected': True, 'diagnostic': str(error)})
    else:
        raise ValueError('profile source tamper was not rejected')
    write(args.out / 'consistency.json', changes)
    return changes


def default_control(args, program, module):
    directory = args.out / 'default-control'
    directory.mkdir()
    source = directory / 'self-source.hl'
    source.write_bytes(program.read_bytes())
    lexer = ROOT / 'compiler/front/lex.hl'
    if f'const source_bytes_max: u64 = {DEFAULT_SOURCE_BYTES_MAX}\n' not in lexer.read_text():
        raise ValueError('canonical default source policy changed')
    run(args, directory, 'interpreter', [args.hl, 'run', lexer,
        '--handler', 'tokenize', '--arg-file', source])
    if args.base.FRONT.finished(directory / 'interpreter.stdout') != b'bound source_bytes_max':
        raise ValueError('old default did not named-reject oversized composed source')
    output = native(args, directory, 'native', module, source)
    if output != b'bound source_bytes_max':
        raise ValueError('restored old profile did not named-reject oversized self source')
    return {'source': pin(source), 'module': pin(module), 'default_source_bytes_max': DEFAULT_SOURCE_BYTES_MAX,
            'interpreter_rejected': True, 'native_rejected': True, 'parser_executed': False}


def qualify():
    global ACTIVE_PINS, ACTIVE_OUT
    parser = argparse.ArgumentParser(description='Separate compiler-source admission profile, not compiler bootstrap.')
    for name in ('out', 'hl', 'host'):
        parser.add_argument('--' + name, type=pathlib.Path, required=True)
    parser.add_argument('--seconds-max', type=int, default=PROCESS_SECONDS_MAX)
    args = parser.parse_args()
    if args.seconds_max < 1:
        raise ValueError('process_seconds_max must be positive')
    for name in ('out', 'hl', 'host'):
        setattr(args, name, getattr(args, name).resolve())
    if args.out.exists():
        raise ValueError('refusing to replace evidence')
    args.out.mkdir(parents=True)
    ACTIVE_OUT = args.out
    paths = [ROOT / value for value in subprocess.check_output(['git', 'ls-files'], cwd=ROOT, text=True).splitlines()]
    paths += [ROOT / 'scripts' / name for name in ('bootstrap-program-profile.py',
              'bootstrap-program-profile-build.py', 'bootstrap-program-profile-fixtures.py')]
    pins = [pin(path) for path in sorted(set(paths))] + [pin(args.hl), pin(args.host)]
    ACTIVE_PINS = pins
    write(args.out / 'source-inputs-pre.json', pins)
    args.base = load('bootstrap-program')
    builder = load('bootstrap-program-profile-build')
    fixture_module = load('bootstrap-program-profile-fixtures')
    program = args.out / 'profile.hl'
    manifest_path = args.out / 'composition.json'
    run(args, args.out, 'compose', [sys.executable, '-B', ROOT / 'scripts/bootstrap-program-profile-build.py',
        '--out', program, '--manifest', manifest_path])
    composition = json.loads(manifest_path.read_bytes())
    policy = composition['policy']['source_bytes_max']
    args.builder = builder
    args.base.OUTPUT_BYTES_MAX = (policy + 1) * 1024
    if len(program.read_bytes()) != policy or policy <= DEFAULT_SOURCE_BYTES_MAX:
        raise ValueError('profile source is not exact length-consistent oversized input policy')
    verify(pins)
    pins += validate(args, composition, manifest_path, program)
    consistency = consistency_cases(args, builder, composition, program)
    args.oracle = args.out / 'oracle'
    pins += compile_oracle(args, policy)
    write(args.out / 'preparation-pins.json', pins)
    module = prepare(args, program, 'profile')
    pins.append(pin(module))
    tracked = args.base.inventory()
    excluded = [case['name'] for case in tracked if len(case['source'].encode('utf8')) > policy]
    if excluded:
        raise ValueError('tracked source admission FAIL: ' + repr(excluded))
    baseline = args.base.item_fixtures() + args.base.statement_fixtures() + args.base.invalid_fixtures() + args.base.depth_fixtures() + tracked
    cases = [{'name': 'smoke/empty', 'source': 'harness h\n', 'accepted': True},
             {'name': 'smoke/program', 'source': 'harness h\nconst n: u64 = 1\nfn f() -> u64 { return n }', 'accepted': True},
             {'name': 'self/composed-source', 'source': program.read_text(), 'accepted': True},
             *baseline, *fixture_module.fixtures(policy)]
    write(args.out / 'manifest.json', {'scope': 'finite integrated lexer/parser source-admission profile',
        'source_bytes_max': policy, 'default_source_bytes_max': DEFAULT_SOURCE_BYTES_MAX,
        'compiler_binary_fixed_point': False, 'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'pins': pins, 'tracked_count': len(tracked), 'excluded_tracked': [],
        'inputs': [{'name': case['name'], 'bytes': len(case['source'].encode('utf8')),
                    'sha256': hashlib.sha256(case['source'].encode('utf8')).hexdigest()} for case in cases]})
    results = []
    try:
        for index, case in enumerate(cases):
            row = compare(args, case, index, program, module)
            results.append(row)
            write(args.out / 'progress.json', results)
        mutations = mutants(args, program)
        captured = builder.capture()
        canonical = builder.load_builder(captured)
        old_source, old_substitutions = builder.substitute(builder.integrated_source(captured, canonical), DEFAULT_SOURCE_BYTES_MAX, canonical)
        builder.verify_captured(captured)
        old = args.out / 'old-policy.hl'
        old.write_bytes(old_source)
        pins.append(pin(old))
        old_module = prepare(args, old, 'old-policy')
        pins.append(pin(old_module))
        control = default_control(args, program, old_module)
        verify(pins)
        if [case['origin'] for case in args.base.inventory()] != [case['origin'] for case in tracked]:
            raise ValueError('tracked inventory changed')
        summary = {'passed': True, 'comparisons': len(results), 'categories':
            {status: sum(row['oracle_status'] == status for row in results) for status in ('ok', 'error', 'lex_error', 'bound')},
            'mutants': mutations, 'default_control': control, 'consistency': consistency, 'pins_unchanged': True, 'universal_resource_proof': False}
        write(args.out / 'summary.json', summary)
        print(json.dumps(summary))
    except BaseException as error:
        write(args.out / 'failure.json', {'first_failure': repr(error), 'completed': len(results),
              'completed_results': results, 'action': 'STOP; no candidate repair or subsequent case',
              'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()})
        verify(pins)
        raise
    return 0


def main():
    try:
        return qualify()
    except BaseException as error:
        if ACTIVE_OUT is not None and not (ACTIVE_OUT / 'failure.json').exists():
            write(ACTIVE_OUT / 'failure.json', {'first_failure': repr(error),
                  'stage': 'preparation before semantic input execution', 'action': 'STOP'})
        verify(ACTIVE_PINS)
        if ACTIVE_OUT is not None:
            write(ACTIVE_OUT / 'post-inputs.json', {'compared': len(ACTIVE_PINS), 'changed': []})
        raise


if __name__ == '__main__':
    sys.exit(main())
