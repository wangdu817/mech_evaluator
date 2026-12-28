import builtins
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
import time

import pytest

from pyteck.respecth.backends.chemkin_cli.protocol import _run_validation
from pyteck.respecth.models import Condition, Mechanism, SimulationCase
from pyteck.respecth.workspace_identity import _private_directory
from pyteck.respecth.workspace_locks import acquire


pytestmark = pytest.mark.skipif(os.name != 'nt', reason='v252 protocol and Job are Windows-specific')


_STUB = r"""
import csv
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import time
from zipfile import ZipFile

stage, fault = sys.argv[1:3]
assert Path.cwd().is_absolute() and str(Path.cwd()).isascii()
assert os.environ['CHEMKIN_VERSION'] == '252'
assert os.environ['T13_ISOLATION_SENTINEL'] == 'child-only'
assert os.environ['TEMP'] == os.environ['TMP']
assert Path(os.environ['TEMP']).resolve().parent == Path.cwd().parent.parent / 'rt'
if fault in (stage + '-hang', stage + '-crash'):
    child = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(60)'])
    Path(stage + '.pid').write_text(str(child.pid))
    if fault.endswith('-crash'):
        ctypes.windll.kernel32.ExitProcess(0xC0000005)
    time.sleep(60)
if fault == stage + '-license':
    print('License checkout failed', file=sys.stderr)
    sys.exit(0)
if stage == 'preprocess':
    assert sys.argv[3:] == ['-i', 'chem.inp', '-o', 'chem.out', '-d', 'therm.dat']
    assert Path('chem.inp').read_bytes().startswith(b'SPECIES')
    assert Path('chemkindata.dtd').read_bytes() == b'<fixture/>'
    species = '2 N2' if fault != 'wrong-link' else '2 O2'
    Path('chem.out').write_text('NUMBER OF SPECIES: 2\nNUMBER OF REACTIONS: 1\n'
                                f'SPECIES TABLE:\n1 H2\n{species}\nNO ERRORS FOUND\n')
    if fault == 'preprocess-zero':
        with Path('chem.out').open('a') as stream:
            stream.write('ERROR: broken mechanism\n')
    Path('chem.asc').write_bytes(b'fixture preprocessor link')
elif stage == 'solve':
    assert sys.argv[3:] == ['-i', 'reactor.inp', '-o', 'reactor.out', '-x', 'solution.zip', '-c', 'chem.asc']
    assert Path('reactor.inp').read_text().startswith('CONV\nENRG\n')
    message = 'THE SPECIFIED END TIME HAS BEEN REACHED'
    if fault == 'solve-zero':
        message += '\nTASK INTERRUPTED'
    Path('reactor.out').write_text(message)
    if fault == 'bad-zip':
        Path('solution.zip').write_bytes(b'truncated')
    else:
        with ZipFile('solution.zip', 'w') as solution:
            solution.writestr('solution.xml', '<fixture/>')
    if fault == 'inputs-changed':
        Path('chem.inp').write_text('changed after preprocess')
    if fault == 'old':
        Path('CKSoln.ckcsv').write_text('unexpected old results')
elif stage == 'export':
    mass = '-mass' in sys.argv
    assert sys.argv[3:] == ['-nosen', '-norop', '-all'] + (['-mass'] if mass else []) + ['solution.zip']
    with ZipFile('solution.zip') as solution:
        assert solution.namelist() == ['solution.xml']
    if fault == 'export-zero':
        print('ERROR: converter returned no results')
    t = list(range(0, 1001, 125))
    temp = [900, 920, 970, 1100, 1000, 950, 925, 913, 905]
    if fault == 'no-ignition':
        temp = [900] * len(t)
    if fault == 'truncated':
        t[-1] = 990
    if fault == 'misaligned' and mass:
        t[5] += 1
    n = len(t)
    x = [.25, .25, .29, .30, .32, .35, .37, .38, .4]
    prefix = 'Mass_fraction_' if mass else 'Mole_fraction_'
    with Path('CKSoln.ckcsv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerows([
            ['Label', 'solution_no_1', n],
            ['Time', 'fortnight' if fault == 'unit' else 'ms', *t],
            ['Temperature', 'K', *temp],
            ['Pressure', 'atm', *([2] * n)],
            ['Volume', 'cm^3', *([2] * n)],
            [prefix + 'H2', '1', *x],
            [prefix + 'N2', '1', *[1 - v for v in x[:-1] if fault != 'short-row'],
             *([] if fault == 'short-row' else [1-x[-1]])],
        ])
    if fault == 'stale-mtime':
        os.utime('CKSoln.ckcsv', (1000000, 1000000))
else:
    raise AssertionError(stage)
"""


@pytest.fixture
def make_job(tmp_path_factory, record_property):
    with TemporaryDirectory(prefix='j-', dir=tmp_path_factory.getbasetemp()) as name:
        parent = Path(name)
        scratch = _private_directory(parent / 's')
        rt = _private_directory(parent / 'rt')
        archive = parent / '归档'
        archive.mkdir()
        install = parent / 'install' / 'v252'
        home = install / 'reaction' / 'chemkin.win64'
        binary = home / 'bin'
        binary.mkdir(parents=True)
        data = home / 'data'
        data.mkdir()
        (data / 'chemkindata.dtd').write_bytes(b'<fixture/>')
        for exe in ('chem.exe', 'GetSolution.exe', 'CKReactorGenericClosed.exe'):
            (binary / exe).write_bytes(b'Non-executable T13 fixture')
        setup = binary / 'run_chemkin_env_setup.bat'
        setup.write_bytes(b'@echo off\r\nset "CHEMKIN_VERSION=252"\r\n'
                          b'set "PATH=%~dp0;%PATH%"\r\n'
                          b'set "T13_ISOLATION_SENTINEL=child-only"\r\n')
        mechanism = parent / '机理.inp'
        mechanism.write_bytes(b'SPECIES\r\nH2 N2\r\nEND\r\nREACTIONS\r\nEND\r\n')
        thermo = parent / '热力学.dat'
        thermo.write_bytes(b'THERMO\nEND\n')
        stub = parent / 'stub.py'
        stub.write_text(_STUB, encoding='utf-8')

        def run(attempt, *, model='profile', fault='good', control=None, global_timeout=25,
                retain_raw='failed', case_override=None):
            targets = [{'key': 'IDT', 'quantity': 'ignition delay', 'units': 's'}] if model == 'ignition' else [
                {'key': 'X', 'quantity': 'species', 'species': 'fuel', 'units': 'mole fraction',
                 'coordinate': .125},
                {'key': 'C', 'quantity': 'species', 'species': 'N2', 'units': 'mol/cm3', 'coordinate': 1.}]
            case = SimulationCase('abc', 'exp', 'group', [0], model,
                   Condition('time', 1.0, 900., 202650., {'fuel': .25, 'N2': .75}, volume=2e-6),
                   Mechanism('mech', str(mechanism), 'gas', 'sealed', {'fuel': 'H2'}, ['H2', 'N2'], False),
                   {'backend': 'chemkin_cli', 'rtol': 1e-9, 'atol': 1e-15, 'time_end': 1.,
                    'ignition_min_intervals': 8, 'history_min_intervals': 8,
                    'ignition_type': {'target': 'temperature', 'type': 'max'}}, targets)
            runtime_tmp = _private_directory(rt / uuid4().hex[:8])
            result = _run_validation(case_override or case, options={'location': str(install), 'retain_raw': retain_raw},
                        mechanism=mechanism, thermo=thermo, reaction_count=1, scratch_root=scratch,
                        archive_root=archive, attempt_id=attempt, runtime_tmp=runtime_tmp,
                        control=control, global_timeout=global_timeout,
                        _stub_command=lambda stage, argv: [sys.executable, '-B', str(stub),
                                                          stage, fault, *argv[1:]])
            receipt = archive / attempt / 'receipt.json'
            if receipt.is_file() and result.metadata.get('reason_code') != 'duplicate_attempt':
                record_property(attempt, receipt.read_text(encoding='utf-8'))
            return result

        yield run, archive, scratch, setup


def _receipt(archive, attempt):
    return json.loads((archive / attempt / 'receipt.json').read_text(encoding='utf-8'))


def _assert_jobs(receipt):
    for stage in receipt['stages'].values():
        if 'job' in stage:
            proof = stage['job']
            assert proof['verified'] and not proof['job_handle_inheritable']
            assert proof['members_after'] == proof['handles_after'] == proof['pipe_fds_after'] == 0


@pytest.mark.parametrize('model', ['ignition', 'profile'])
def test_engineering_results_bind_history_and_parent_env(make_job, monkeypatch, model):
    from pyteck.respecth.models import file_hash
    from pyteck.respecth.recovery import result_quality

    run, archive, scratch, _ = make_job
    parent_import = builtins.__import__

    def blocked(name, *args, **kw):
        if name.startswith('ansys.chemkin'):
            raise AssertionError(name)
        return parent_import(name, *args, **kw)

    monkeypatch.setattr(builtins, '__import__', blocked)
    before = dict(os.environ)
    result = run(model, model=model)
    assert dict(os.environ) == before
    receipt = _receipt(archive, model)
    assert result.status == receipt['status'] == 'success', receipt
    assert receipt['license_status'] == 'surrogate_only'
    assert receipt['qualification'] == 'HOLD' and receipt['production_enabled'] is False
    assert set(receipt['stages']) == {'prepare', 'environment', 'preprocess', 'solve', 'export',
                                     'export_mass', 'parse', 'commit'}
    _assert_jobs(receipt)
    assert result_quality(asdict(result))['history_integrity'] == 'complete'
    assert receipt['artifacts']['trajectory.h5'] == file_hash(result.history_path)
    assert receipt['artifacts']['trajectory.h5'] == result.metadata['history_receipt']['sha256']
    if model == 'profile':
        assert result.predictions['X'] == .25
        assert result.predictions['C'] == pytest.approx(.6 * 202650 / (8.31446261815324 * 905))
    else:
        assert .25 < result.predictions['IDT'] < .5
    assert not list(scratch.iterdir())
    assert not (archive / model / 'runtime.env').exists()
    assert not (archive / model / 'solution.zip').exists()


@pytest.mark.parametrize('fault,code', [
    ('wrong-link', 'preprocess_failed'), ('inputs-changed', 'input_changed'), ('old', 'stale_output'), ('stale-mtime', 'stale_output'),
    ('unit', 'unit_unknown'), ('no-ignition', 'no_ignition'), ('preprocess-zero', 'preprocess_failed'),
    ('solve-zero', 'not_converged'), ('export-zero', 'export_failed'), ('bad-zip', 'output_incomplete'),
    ('truncated', 'output_incomplete'), ('short-row', 'output_incomplete'), ('misaligned', 'output_incomplete'),
    ('preprocess-license', 'license_error'), ('solve-license', 'license_error'),
    ('export-license', 'license_error'), ('solve-crash', 'process_crash'),
])
def test_failed_protocol_never_publishes_a_trajectory(make_job, fault, code):
    run, archive, scratch, _ = make_job
    result = run(fault, fault=fault, model='ignition')
    receipt = _receipt(archive, fault)
    assert result.metadata.get('reason_code') == code, receipt
    assert result.status != 'success' and not result.history_path and not result.predictions
    assert not (archive / fault / 'trajectory.h5').exists()
    assert receipt['license_status'] == ('unavailable' if code == 'license_error' else
              'surrogate_only' if 'export' in receipt['stages'] else 'unknown')
    _assert_jobs(receipt)
    assert not list(scratch.iterdir())
    with acquire(archive / fault / 'attempt.lock', 'exclusive', time.monotonic() + 1):
        pass


@pytest.mark.parametrize('stage', ['preprocess', 'solve', 'export'])
@pytest.mark.parametrize('control', ['skip', 'cancel'])
def test_active_job_control_cleans_descendants(make_job, stage, control):
    run, archive, scratch, _ = make_job
    result = run(stage, fault=stage+'-hang',
                 control=lambda: control if list(scratch.glob('*/'+stage+'.pid')) else None)
    receipt = _receipt(archive, stage)
    assert result.status == ('skipped' if control == 'skip' else 'cancelled'), receipt
    proof = receipt['stages'][stage]['job']
    assert proof['forced'] and proof['members_before'] >= 3
    _assert_jobs(receipt)
    assert not list(scratch.iterdir())


def test_timeout_and_environment_failure(make_job):
    run, archive, scratch, setup = make_job
    result = run('timeout', fault='preprocess-hang', global_timeout=12)
    receipt = _receipt(archive, 'timeout')
    assert result.metadata['reason_code'] == 'timeout', receipt
    assert receipt['stages']['preprocess']['job']['forced']
    _assert_jobs(receipt)
    setup.write_bytes(b'@echo off\r\nset "CHEMKIN_VERSION=252"\r\nexit /b 1\r\n')
    result = run('bad-env')
    receipt = _receipt(archive, 'bad-env')
    assert result.metadata['reason_code'] == 'environment_failed', receipt
    assert not receipt['environment_ready']
    _assert_jobs(receipt)
    assert not list(scratch.iterdir())


def test_duplicate_concurrent_attempt_is_not_submitted_twice(make_job):
    run, archive, scratch, _ = make_job
    with ThreadPoolExecutor(max_workers=3) as threads:
        tasks = [threads.submit(run, attempt, retain_raw='all') for attempt in ('same', 'same', 'distinct')]
        results = [f.result(timeout=35) for f in tasks]
    assert sorted(r.status for r in results) == ['invalid_input', 'success', 'success']
    assert [r.metadata['reason_code'] for r in results if r.status == 'invalid_input'] == ['duplicate_attempt']
    assert _receipt(archive, 'same')['scratch_id'] != _receipt(archive, 'distinct')['scratch_id']
    assert not list(scratch.iterdir())
    for attempt in ('same', 'distinct'):
        assert (archive / attempt / 'solution.zip').is_file()
        _assert_jobs(_receipt(archive, attempt))


@pytest.mark.parametrize('control', ['skip', 'cancel'])
def test_environment_control_releases_job_and_lock(make_job, control):
    run, archive, scratch, setup = make_job
    setup.write_bytes(b'@echo off\r\nset "CHEMKIN_VERSION=252"\r\n'
                      b'echo started>environment.entered\r\n'
                      b'"%SystemRoot%\\System32\\ping.exe" -n 40 127.0.0.1 >nul\r\n')
    result = run('env-control', control=lambda: control
                 if list(scratch.glob('*/environment.entered')) else None)
    evidence = _receipt(archive, 'env-control')
    assert result.status == ('skipped' if control == 'skip' else 'cancelled'), evidence
    assert evidence['stages']['environment']['job']['forced']
    assert not evidence['environment_ready'] and evidence['license_status'] == 'unknown'
    _assert_jobs(evidence)
    assert not list(scratch.iterdir())
    with acquire(archive / 'env-control' / 'attempt.lock', 'exclusive', time.monotonic() + 1):
        pass


def test_external_trajectory_reads_and_scores_without_installation(make_job, tmp_path, monkeypatch):
    from pyteck.respecth import runner, solvers
    from pyteck.respecth.atomic_io import atomic_json
    from pyteck.respecth.backends import environment
    from pyteck.respecth.backends.chemkin_cli import discovery, protocol
    from pyteck.respecth.reader import load_experiment
    from pyteck.respecth.result_access import load_package_run, offline_evaluation
    from pyteck.respecth.result_package import export_result, import_result, inspect_result

    run, archive, _, _ = make_job
    xml = Path(__file__).resolve().parents[1] / 'examples/respecth/synthetic-ignition.xml'
    experiment = load_experiment(xml)
    series = experiment.observations[0]
    point = series.point_indices[0]
    target = dict(key='IDT', series_id=series.id, point_indices=[point], group_id=series.group_id,
                  experimental=series.y[0], units=series.units, quantity=series.quantity,
                  property_id=series.property_id, species=series.species)
    definition = {'target': 'temperature', 'type': 'max'}
    experiment.ignition_type = definition
    mechanism = Mechanism('fixture', '', 'gas', 'fixture', {'fuel': 'H2'}, ['H2', 'N2'], False)
    case = SimulationCase('opaque', experiment.id, series.group_id, [point], 'ignition',
            Condition('temperature', 900., 900., 202650., {'fuel': .25, 'N2': .75}, volume=2e-6),
            mechanism, {'backend': 'chemkin_cli', 'time_end': 1., 'ignition_min_intervals': 8,
                        'rtol': 1e-9, 'atol': 1e-15, 'ignition_type': definition}, [target])
    result = run('external', model='ignition', case_override=case)
    assert result.status == 'success', _receipt(archive, 'external')
    source = archive / 'external'
    (source / 'inputs').mkdir()
    (source / 'inputs' / f'{experiment.id}.xml').write_bytes(xml.read_bytes())
    atomic_json(source / 'manifest.json', dict(status='completed', config={
        'output': str(source), 'scoring': {}, 'figure': {}, 'mechanisms': [], 'datasets': [str(xml)]},
        experiments=[asdict(experiment)], cases=[asdict(case)], results=[asdict(result)]))
    package = tmp_path / 'external.ptresult.zip'
    export_result(source, package)
    before = package.read_bytes()

    def forbidden(*_args, **_kwargs):
        pytest.fail('External result view attempted native discovery or solving')

    monkeypatch.setattr(environment, 'doctor', forbidden)
    monkeypatch.setattr(discovery, '_discover', forbidden)
    monkeypatch.setattr(protocol, '_discover', forbidden)
    monkeypatch.setattr(solvers, 'simulate_case', forbidden)
    monkeypatch.setattr(runner, 'simulate_case', forbidden)
    head = inspect_result(package)
    assert head['status'] == 'ready' and head['capabilities']['can_view']
    stored = import_result(package, tmp_path / 'external-lib')
    manifest, experiments, cases, results = load_package_run(
        stored['directory'], stored)
    assert results[0].metadata['backend'] == 'chemkin_cli'
    report = offline_evaluation(manifest, experiments, cases, results, {})
    assert report['rows'][0]['ranking_status'] == 'success'
    assert package.read_bytes() == before

