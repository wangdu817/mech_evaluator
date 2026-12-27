"""V252 closed-batch validation protocol. Production admission stays closed."""
from dataclasses import asdict, replace
import math
import os
from pathlib import Path
import re
import shutil
import time
from zipfile import BadZipFile, ZipFile

from ...atomic_io import atomic_json
from ...models import CaseResult, file_hash
from ...recovery import seal_result
from ...solvers import _save_history
from ...workspace_locks import acquire
from .capabilities import MODEL_PROGRAMS
from .discovery import _discover
from .identity import preview_identity
from .inputs import preview_chemkin_cli_inputs
from .parse import parse_solution
from .process import (ProtocolError, checked_output, checkpoint, execute, expect_absent,
                      inspect_logs)


_EXPORT = ('-nosen', '-norop', '-all')
_SHELL_UNSAFE = re.compile(r'[%!^&|<>";\r\n]')
_KEEP_ENV = {'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
             'PROGRAMW6432', 'PROGRAMDATA', 'ALLUSERSPROFILE', 'USERPROFILE', 'APPDATA',
             'LOCALAPPDATA', 'USERNAME', 'ANSYSLMD_LICENSE_FILE', 'ANSYSLI_SERVERS',
             'LM_LICENSE_FILE', 'PYTHONUTF8', 'PYTHONDONTWRITEBYTECODE'}
_PREPROCESS_DONE = 'NO ERRORS FOUND'
_SOLVE_DONE = 'THE SPECIFIED END TIME HAS BEEN REACHED'
_INPUTS = ('chem.inp', 'therm.dat', 'tran.dat', 'reactor.inp', 'chemkindata.dtd')
_RAW = ('chem.asc', 'solution.zip', 'CKSoln.ckcsv', 'mass.ckcsv')


def _installed(installation, name, stage, runtime):
    record = installation.report['components'][name]
    path = installation.paths.get(name)
    try:
        valid = (path and path.is_absolute() and path == path.resolve(strict=True)
                 and path.is_relative_to(installation.root)
                 and file_hash(path) == runtime['components'][name] == record['sha256'])
    except (OSError, ValueError, RuntimeError, KeyError):
        valid = False
    if not valid:
        raise ProtocolError('installation_changed', stage, name)
    return path


def _environment(installation, runtime, directory, launch):
    stage = 'environment'
    setup = _installed(installation, 'run_chemkin_env_setup.bat', stage, runtime)
    for name in runtime['components']:
        _installed(installation, name, stage, runtime)
    system = Path(os.environ.get('SystemRoot', '')) / 'System32'
    cmd = system / 'cmd.exe'
    if os.name != 'nt' or not cmd.is_absolute() or _SHELL_UNSAFE.search(str(setup)):
        raise ProtocolError('environment_failed', stage, 'unsupported command interpreter or setup path')
    env = {key.upper(): value for key, value in os.environ.items() if key.upper() in _KEEP_ENV}
    env.update(PATH=str(system), TEMP=str(directory), TMP=str(directory), COMSPEC=str(cmd),
               PYTECK_CK_SETUP=str(setup), **{'AWP_ROOT252': str(installation.root)})
    wrapper = directory / 'init.bat'
    wrapper.write_bytes(b'@echo off\r\ncall "%PYTECK_CK_SETUP%" >setup.log 2>&1\r\n'
                        b'if errorlevel 1 exit /b 1\r\nset >runtime.env\r\n')
    try:
        launch(stage, [str(cmd), '/d', '/u', '/v:off', '/c', 'init.bat'], env,
               ('runtime.env', 'setup.log'), diagnostic='setup.log')
        exported = {}
        for line in (directory / 'runtime.env').read_text(encoding='utf-16-le').splitlines():
            key, sep, value = line.partition('=')
            if key and sep:
                exported[key.upper()] = value
        version = exported.get('CHEMKIN_VERSION', exported.get('CHEMKIN_VERS', ''))
        if not re.fullmatch(r'[vV]?25\.?2(?:\.[0-9]{1,4})?', version.strip()):
            raise ProtocolError('version_mismatch', stage, 'runtime release does not match v252')
        paths = exported.get('PATH', '').split(os.pathsep)
        bin_path = next((item for item in paths if item and
                         (Path(item.strip('"')) / 'chem.exe').is_file()), '')
        if not bin_path or Path(bin_path.strip('"')).resolve() != setup.parent:
            raise ProtocolError('environment_failed', stage, 'runtime bin does not match inspected bin')
        # Child runtime changes are scoped to this attempt. The capture never leaves scratch.
        exported.pop('PYTECK_CK_SETUP', None)
        exported.update(TEMP=str(directory), TMP=str(directory))
        return exported
    finally:
        (directory / 'runtime.env').unlink(missing_ok=True)
        wrapper.unlink(missing_ok=True)


def _parameters(case):
    if case.kind == 'ignition':
        end = case.config['time_end']
        intervals = max(8, case.config.get('ignition_min_intervals', 1000))
    else:
        coordinates = [target.get('coordinate', case.condition.scan_value) for target in case.targets]
        if not coordinates or any(not math.isfinite(t) or t < 0. for t in coordinates):
            raise ProtocolError('input_invalid', 'prepare', 'invalid profile times')
        end = max(coordinates)
        intervals = max(8, case.config.get('history_min_intervals', 100))
    condition = case.condition
    return {'temperature_K': condition.temperature, 'pressure_Pa': condition.pressure,
            'volume_m3': 1. if condition.volume is None else condition.volume,
            'end_time_s': end, 'sample_interval_s': end / intervals,
            'rtol': case.config['rtol'], 'atol': case.config['atol'],
            'mole_fractions': condition.composition}


def _checked_chemistry(path, case, reaction_count):
    text = path.read_text(encoding='utf-8', errors='replace')
    species_count = re.search(r'NUMBER OF (?:GAS(?:-PHASE)? )?SPECIES\s*[:=]\s*(\d+)', text, re.I)
    reactions = re.search(r'NUMBER OF (?:GAS(?:-PHASE)? )?REACTIONS\s*[:=]\s*(\d+)', text, re.I)
    table = re.search(r'^\s*SPECIES TABLE:\s*$', text, re.I | re.M)
    reported = [] if table is None else re.findall(
        r'^\s*\d+\s+(\S+)\s*$', text[table.end():], re.M)
    if (species_count is None or reactions is None or int(reactions[1]) != reaction_count
            or int(species_count[1]) != len(reported)
            or len(set(reported)) != len(reported) or set(reported) != set(case.mechanism.species)):
        raise ProtocolError('preprocess_failed', 'preprocess', 'species or reaction table mismatch')


def _checked_zip(path):
    try:
        with ZipFile(path) as solution:
            if not any(not info.is_dir() and info.file_size and info.filename.lower().endswith('.xml')
                       for info in solution.infolist()) or solution.testzip() is not None:
                raise ValueError()
    except (BadZipFile, OSError, ValueError, RuntimeError):
        raise ProtocolError('output_incomplete', 'solve', 'invalid solution archive') from None


def _archive(directory, target, names):
    records = {}
    for name in names:
        source = directory / name
        if not source.is_file() or source.is_symlink():
            continue
        checksum = file_hash(source)
        with source.open('rb') as stream, (target / name).open('xb') as out:
            shutil.copyfileobj(stream, out)
            out.flush()
            os.fsync(out.fileno())
        if file_hash(target / name) != checksum:
            raise ProtocolError('commit_failed', 'commit', name)
        records[name] = checksum
    return records


def _run_validation(case, *, options, mechanism, thermo, reaction_count, scratch_root,
                    archive_root, attempt_id, transport=None, control=None, global_timeout=None,
                    _stub_command=None):
    """Internal non-production entry. A local trusted caller supplies an explicit installation.

    The private stub seam replaces only program execution arguments, never the
    environment setup, result checks, or Job ownership. No config can set it.
    """
    from ..config import _validate_chemkin_cli_options
    from ...workspace_identity import scratch_preflight

    start = time.monotonic()
    stage = 'prepare'
    if case.config.get('backend') != 'chemkin_cli' or case.kind not in ('ignition', 'profile'):
        return CaseResult(case.id, 'unsupported', reason='Chemkin CLI closed-batch models only')
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', attempt_id):
        raise ValueError('Invalid attempt ID')
    options = _validate_chemkin_cli_options(options)
    if not options.get('location'):
        raise ValueError('Validation requires an explicit trusted local installation')
    if type(reaction_count) is not int or reaction_count < 1:
        raise ValueError('Validation requires a positive frozen reaction count')
    timeout = options['timeout_seconds']
    if global_timeout is not None:
        if not math.isfinite(global_timeout) or global_timeout <= 0:
            raise ValueError('Invalid global timeout')
        timeout = min(timeout, global_timeout)
    deadline = start + timeout
    scratch_root = Path(scratch_root).absolute()
    archive_root = Path(archive_root).resolve(strict=True)
    if archive_root.is_relative_to(scratch_root) or scratch_root.is_relative_to(archive_root):
        raise ValueError('Calculation scratch and validation archive must be separate')
    admission = scratch_preflight(scratch_root, internal_path='ckp-12345678/CKSoln.ckcsv')
    if not admission['can_compute']:
        return CaseResult(case.id, 'invalid_input', reason='Chemkin CLI scratch unavailable',
                          metadata={'reason_code': admission['reason']['code']})
    target = archive_root / attempt_id
    try:
        target.mkdir()
    except FileExistsError:
        return CaseResult(case.id, 'invalid_input', reason='Validation attempt already exists',
                          metadata={'reason_code': 'duplicate_attempt'})
    evidence = {'attempt_id': attempt_id, 'case_id': case.id, 'qualification': 'HOLD',
                'production_enabled': False, 'license_status': 'unknown',
                'environment_ready': False, 'scratch': {**admission}, 'stages': {}}
    directory = None

    def launch(name, argv, env, outputs, *, diagnostic=None, required=None, key=None):
        nonlocal stage
        stage = key or name
        item = evidence['stages'][stage] = {'state': 'running'}
        checkpoint(deadline, control, stage)
        expect_absent(directory, outputs, stage)
        launched = time.time_ns()
        exitcode = execute(argv, directory, env, stage,
                           deadline, control, item)
        report = (directory / diagnostic) if diagnostic and (directory / diagnostic).is_file() else None
        inspect_logs(directory, stage, exitcode, item, report=report, required=required)
        for output in outputs:
            if output != diagnostic:
                checked_output(directory, output, stage, launched)
        item['state'] = 'ok'

    def program(name, executable, args, env, outputs, **kwargs):
        path = _installed(installation, executable, name, runtime)
        argv = [str(path), *args]
        if _stub_command is not None:
            argv = _stub_command(name, argv)
        launch(name, argv, env, outputs, **kwargs)

    with acquire(target / 'attempt.lock', 'exclusive', time.monotonic() + 2.):
        try:
            evidence['stages'][stage] = {'state': 'running'}
            checkpoint(deadline, control, stage)
            installation, _, _ = _discover(options, model=case.kind)
            if installation.report['code'] != 'ok':
                raise ProtocolError(installation.report['code'], stage)
            parameters = _parameters(case)
            report = {**installation.report, 'backend': 'chemkin_cli'}
            preview = preview_chemkin_cli_inputs(model=case.kind, version=report['actual_version'],
                        mechanism=mechanism, thermo=thermo, transport=transport, parameters=parameters,
                        scratch_root=scratch_root, phase=case.mechanism.phase,
                        species_map=case.mechanism.species_map, protected_roots=(archive_root,))
            if preview['code'] != 'ok':
                raise ProtocolError(preview['code'], stage, preview['reason'])
            directory = scratch_root / preview['preview_id']
            runtime, scientific = preview_identity(report, preview)
            scientific['reaction_count'] = reaction_count
            frozen_runtime = case.config.get('_backend_runtime')
            if frozen_runtime and frozen_runtime != runtime:
                raise ProtocolError('version_mismatch', stage, 'frozen build or template differs')
            evidence.update(runtime=runtime, scientific=scientific, scratch_id=directory.name)
            dtd = _installed(installation, 'chemkindata.dtd', stage, runtime)
            shutil.copyfile(dtd, directory / 'chemkindata.dtd')
            if file_hash(directory / 'chemkindata.dtd') != runtime['components']['chemkindata.dtd']:
                raise ProtocolError('installation_changed', stage, 'chemkindata.dtd')
            evidence['stages']['prepare']['state'] = 'ok'

            environment = _environment(installation, runtime, directory, launch)
            evidence['environment_ready'] = True
            program('preprocess', 'chem.exe', ['-i', 'chem.inp', '-o', 'chem.out', '-d', 'therm.dat'],
                    environment, ('chem.out', 'chem.asc'), diagnostic='chem.out', required=_PREPROCESS_DONE)
            _checked_chemistry(directory / 'chem.out', case, reaction_count)
            evidence['preprocessed_sha256'] = file_hash(directory / 'chem.asc')
            program('solve', MODEL_PROGRAMS[case.kind],
                    ['-i', 'reactor.inp', '-o', 'reactor.out', '-x', 'solution.zip', '-c', 'chem.asc'],
                    environment, ('reactor.out', 'solution.zip'), diagnostic='reactor.out', required=_SOLVE_DONE)
            _checked_zip(directory / 'solution.zip')
            evidence['license_status'] = 'surrogate_only' if _stub_command else 'solve_completed'
            evidence['solution_sha256'] = file_hash(directory / 'solution.zip')

            expect_absent(directory, ('CKSolnList.txt', 'mass.ckcsv'))
            program('export', 'GetSolution.exe', [*_EXPORT, 'solution.zip'], environment, ('CKSoln.ckcsv',))
            expect_absent(directory, ('CKSolnList.txt',))
            (directory / 'CKSoln.ckcsv').rename(directory / 'mole.ckcsv')
            program('export', 'GetSolution.exe', [*_EXPORT, '-mass', 'solution.zip'], environment,
                    ('CKSoln.ckcsv',), key='export_mass')
            (directory / 'CKSoln.ckcsv').rename(directory / 'mass.ckcsv')
            (directory / 'mole.ckcsv').rename(directory / 'CKSoln.ckcsv')
            expect_absent(directory, ('CKSolnList.txt',))
            if file_hash(directory / 'solution.zip') != evidence['solution_sha256']:
                raise ProtocolError('stale_output', 'export', 'solution was modified during export')

            for name, record in preview['files'].items():
                if file_hash(directory / name) != record['sha256']:
                    raise ProtocolError('input_changed', 'parse', name)
            if file_hash(directory / 'chem.asc') != evidence['preprocessed_sha256']:
                raise ProtocolError('input_changed', 'parse', 'chem.asc')

            stage = 'parse'
            evidence['stages'][stage] = {'state': 'running'}
            checkpoint(deadline, control, stage)
            history, predictions, solver = parse_solution(directory / 'CKSoln.ckcsv',
                         directory / 'mass.ckcsv', case, parameters, preview['fields']['REAC']['written_value'])
            evidence['stages'][stage]['state'] = 'ok'
            stage = 'commit'
            checkpoint(deadline, control, stage)
            validation = {'requested': False, 'passed': True, 'method': 'solver_completion'}
            mechanism_data = case.mechanism.provenance
            case = replace(case, config={**case.config, '_backend_runtime': runtime},
                           mechanism=replace(case.mechanism, provenance={**mechanism_data,
                               'backend_inputs': {**mechanism_data.get('backend_inputs', {}), 'chemkin_cli': {
                                   'scientific_identity': scientific}}}))
            history_file = directory / 'trajectory.h5'
            _save_history(history_file, history, case, validation)
            result = CaseResult(case.id, 'success', predictions, history_path=str(history_file),
                                validation=validation, metadata={'backend': 'chemkin_cli',
                                    'chemkin_version': runtime['chemkin_version'], 'solver': solver,
                                    'qualification': 'HOLD', 'validation_only': True})
            result = seal_result(result, case)
        except (ProtocolError, OSError, KeyError, ValueError, TypeError) as error:
            if isinstance(error, ProtocolError):
                code, stage = error.code, error.stage
            else:
                code = 'input_invalid' if stage == 'prepare' else ('commit_failed' if stage == 'commit' else 'stage_failed')
            if code == 'license_error':
                evidence['license_status'] = 'unavailable'
            failed = evidence['stages'].setdefault(stage, {})
            failed['state'] = code
            if not isinstance(error, ProtocolError):
                failed['exception_type'] = type(error).__name__
                failed['os_error'] = getattr(error, 'winerror', None) or getattr(error, 'errno', None)
            status = {'skipped': 'skipped', 'cancelled': 'cancelled', 'no_ignition': 'no_ignition',
                      'input_invalid': 'invalid_input'}.get(code, 'solver_failed')
            result = CaseResult(case.id, status, reason=f'{stage}: {code}',
                                metadata={'reason_code': code, 'stage': stage, 'qualification': 'HOLD'})

        jobs_drained = all('job' not in item or (item['job'].get('members_after') == 0
                           and item['job'].get('handles_after') == 0)
                           for item in evidence['stages'].values())
        if directory is not None and not jobs_drained:
            evidence['scratch_cleaned'] = False
            evidence['scratch_action'] = 'quarantined'
        if directory is not None and jobs_drained:
            try:
                raw = options['retain_raw']
                names = (*_INPUTS, *_RAW) if raw == 'all' or raw == 'failed' and result.status != 'success' else _INPUTS
                evidence['artifacts'] = _archive(directory, target, names)
                if result.status == 'success':
                    checkpoint(deadline, control, 'commit')
                    evidence['artifacts'].update(_archive(directory, target, ('trajectory.h5',)))
                    result = replace(result, history_path=str(target / 'trajectory.h5'))
                shutil.rmtree(directory)
                evidence['scratch_cleaned'] = True
            except (OSError, ProtocolError) as exc:
                code = exc.code if isinstance(exc, ProtocolError) else 'commit_failed'
                evidence['stages'].setdefault('commit', {})['state'] = code
                result = CaseResult(case.id, code if code in ('cancelled', 'skipped') else 'solver_failed',
                                    reason=f'commit: {code}', metadata={'reason_code': code})
            finally:
                if directory.exists():
                    try:
                        shutil.rmtree(directory)
                        evidence['scratch_cleaned'] = True
                    except OSError:
                        evidence['scratch_cleaned'] = False
        if result.status == 'success':
            try:
                checkpoint(deadline, control, 'commit')
            except ProtocolError as exc:
                (target / 'trajectory.h5').unlink(missing_ok=True)
                evidence['artifacts'].pop('trajectory.h5', None)
                evidence['stages']['commit'] = {'state': exc.code}
                result = CaseResult(case.id, exc.code if exc.code in ('cancelled', 'skipped') else 'solver_failed',
                                    reason=str(exc), metadata={'reason_code': exc.code})
            else:
                evidence['stages']['commit'] = {'state': 'ok'}
        atomic_json(target / 'case.json', asdict(result))
        evidence['case_sha256'] = file_hash(target / 'case.json')
        evidence['status'] = result.status
        atomic_json(target / 'receipt.json', evidence)
    return result

