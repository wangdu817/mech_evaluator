"""V252 closed-batch validation protocol. Production admission stays closed."""
from dataclasses import asdict, replace
import math
import os
from pathlib import Path
import re
import shutil
import stat
import sys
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
from .inputs import _scratch_root, preview_chemkin_cli_inputs
from .parse import parse_solution
from .process import (ProtocolError, _utc, checkpoint, expect_absent, job_gate,
                      persist_stage, run_stage)


_EXPORT = ('-nosen', '-norop', '-all')
_SHELL_UNSAFE = re.compile(r'[%!^&|<>";\r\n]')
_KEEP_ENV = {'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
             'PROGRAMW6432', 'PROGRAMDATA', 'ALLUSERSPROFILE', 'USERPROFILE', 'APPDATA',
             'LOCALAPPDATA', 'USERNAME', 'ANSYSLMD_LICENSE_FILE', 'ANSYSLI_SERVERS',
             'LM_LICENSE_FILE', 'PYTHONUTF8', 'PYTHONDONTWRITEBYTECODE'}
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


_RELEASE_KEYS = {'CHEMKIN_VERSION', 'CHEMKIN_VERS'}
_RELEASE_NUMBER = re.compile(r'[vV]?25\.?2(?:\.([0-9]{1,4}))?')
_USER_CONFIG = {'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'}
_LICENSE_CONFIG = {'ANSYSLMD_LICENSE_FILE', 'LM_LICENSE_FILE'}


def _check_release(pairs):
    versions = {}
    patches = set()
    for key, value in pairs:
        if key not in _RELEASE_KEYS:
            continue
        text = value.strip()
        numeric = _RELEASE_NUMBER.fullmatch(text)
        if key in versions or (text != '2025 R2' and not numeric):
            raise ProtocolError('version_mismatch', 'environment', 'invalid or repeated runtime version')
        if numeric and numeric[1] is not None:
            patches.add(int(numeric[1]))
        versions[key] = text
    if not versions or len(patches) > 1:
        raise ProtocolError('version_mismatch', 'environment', 'missing or conflicting runtime version')


def _environment(installation, runtime, directory, launch, *, runtime_tmp):
    stage = 'environment'
    setup = _installed(installation, 'run_chemkin_env_setup.bat', stage, runtime)
    for name in runtime['components']:
        _installed(installation, name, stage, runtime)
    system = Path(os.environ.get('SystemRoot', '')) / 'System32'
    cmd = system / 'cmd.exe'
    if os.name != 'nt' or not cmd.is_absolute() or _SHELL_UNSAFE.search(str(setup)):
        raise ProtocolError('environment_failed', stage, 'unsupported command interpreter or setup path')
    runtime_tmp = Path(runtime_tmp)
    if (not runtime_tmp.is_absolute() or not runtime_tmp.is_dir()
            or runtime_tmp.resolve() != runtime_tmp or len(str(runtime_tmp)) > 64
            or not str(runtime_tmp).isascii() or runtime_tmp.is_relative_to(directory)
            or directory.is_relative_to(runtime_tmp)):
        raise ProtocolError('runtime_tmp_invalid', stage)
    env = {key.upper(): value for key, value in os.environ.items() if key.upper() in _KEEP_ENV}
    env.update(PATH=str(system), TEMP=str(runtime_tmp), TMP=str(runtime_tmp), COMSPEC=str(cmd),
               PYTECK_CK_SETUP=str(setup), **{'AWP_ROOT252': str(installation.root)})
    wrapper = directory / 'init.bat'
    capture = directory / 'runtime.env'
    expect_absent(directory, (wrapper.name, capture.name), stage)
    wrapper.write_bytes(b'@echo off\r\ncall "%PYTECK_CK_SETUP%" >setup.log 2>&1\r\n'
                        b'if errorlevel 1 exit /b 1\r\nset >runtime.env\r\n')
    try:
        launch(stage, [str(cmd), '/d', '/u', '/v:off', '/c', 'init.bat'], env,
               (capture.name, 'setup.log'), diagnostic='setup.log')
        pairs = [(key.upper(), value) for line in capture.read_text(encoding='utf-16-le').splitlines()
                 for key, sep, value in (line.partition('='),) if key and sep]
        _check_release(pairs)
        exported = dict(pairs)
        keys = _USER_CONFIG | _LICENSE_CONFIG | {key for key in env.keys() | exported.keys()
                                                   if key.startswith('ANSYSLI_')}
        if any(exported.get(key) != env.get(key) for key in keys):
            raise ProtocolError('environment_config_changed', stage, 'user or licensing environment changed')
        if exported.get('HOME'):
            home = Path(exported['HOME'])
            profile = Path(env['USERPROFILE']) if env.get('USERPROFILE') else None
            if not home.is_absolute() or profile is None or not home.resolve().is_relative_to(profile.resolve()):
                raise ProtocolError('environment_config_changed', stage, 'unapproved HOME')
        paths = exported.get('PATH', '').split(os.pathsep)
        bin_path = next((item for item in paths if item and
                         (Path(item.strip('"')) / 'chem.exe').is_file()), '')
        if not bin_path or Path(bin_path.strip('"')).resolve() != setup.parent:
            raise ProtocolError('environment_failed', stage, 'runtime bin does not match inspected bin')
        exported.pop('PYTECK_CK_SETUP', None)
        exported.update(TEMP=str(runtime_tmp), TMP=str(runtime_tmp))
        return exported
    finally:
        primary = sys.exception()
        try:
            capture.unlink(missing_ok=True)
            wrapper.unlink(missing_ok=True)
        except OSError:
            if not isinstance(primary, ProtocolError) or primary.code != 'license_error':
                raise ProtocolError('runtime_capture_cleanup_failed', stage) from None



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


_SPECIES_MARKER = re.compile(r'^\s*SPECIES\s+S\s+G\s+MOLECULAR\s+TEMPERATURE\s+ELEMENT COUNT\s*$', re.I)
_REACTION_MARKER = re.compile(r'^\s*REACTIONS CONSIDERED\s+A\s+b\s+E\s*$', re.I)
_UNITS_MARKER = re.compile(r'^\s*UNITS for the preceding reactions\b', re.I)
_SUMMARY = re.compile(r'^\s*NUMBER OF (?:GAS(?:-PHASE)? )?(SPECIES|REACTIONS)\s*[:=]\s*(\d+)\s*$', re.I)
_SUMMARY_LEAD = re.compile(r'^\s*NUMBER OF (?:GAS(?:-PHASE)? )?(?:SPECIES|REACTIONS)\b', re.I)
_SUMMARY_TABLE = re.compile(r'^\s*SPECIES TABLE:\s*$', re.I)
_INDEX = re.compile(r'^\s*(\d+)\.\s*(.*?)\s*$')
_SUSPECT_INDEX = re.compile(r'^\s*\d')
_FLOAT = re.compile(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?')
_EQUATION = re.compile(r'([^<>=]+?)(<=>|=>|=)([^<>=]+)')
_CONTINUATION = re.compile(r'\s*(?:\S+\s+Enhanced by\s+|Low pressure limit:\s+|TROE centering:\s+)(.+)', re.I)


def _finite(value):
    return bool(_FLOAT.fullmatch(value)) and math.isfinite(float(value.upper().replace('D', 'E')))


def _native_table(lines, first, second, end, expected, reaction_count):
    if first + 1 >= second:
        return False
    element_header = lines[first + 1].split()
    if element_header[:6] != ['CONSIDERED', 'E', 'E', 'WEIGHT', 'LOW', 'HIGH'] or len(element_header) < 7:
        return False
    columns = len(element_header)
    name_rows = []
    for line in lines[first + 2:second]:
        if not _SUSPECT_INDEX.match(line):
            continue
        row = _INDEX.fullmatch(line)
        fields = row[2].split() if row else []
        if (len(fields) != columns or fields[1] != 'G' or not re.fullmatch(r'[+-]?\d+', fields[2])
                or not all(_finite(v) for v in fields[3:6])
                or not all(re.fullmatch(r'\d+', v) for v in fields[6:])
                or int(row[1]) != len(name_rows) + 1):
            return False
        name_rows.append(fields[0])
    count = 0
    for line in lines[second + 1:end]:
        if not line.strip():
            continue
        row = _INDEX.fullmatch(line)
        if row:
            fields = row[2].rsplit(None, 3)
            if len(fields) != 4 or not all(_finite(v) for v in fields[1:]):
                return False
            equation = _EQUATION.fullmatch(fields[0])
            if (not equation or not equation[1].strip() or not equation[3].strip()
                    or int(row[1]) != count + 1):
                return False
            count += 1
            continue
        continuation = _CONTINUATION.fullmatch(line)
        if count and (line.strip().upper() == 'DECLARED DUPLICATE REACTION...'
                      or continuation and all(_finite(v) for v in continuation[1].split())):
            continue
        return False
    return count == reaction_count and len(name_rows) == len(expected) and set(name_rows) == expected


def _checked_chemistry(path, case, reaction_count):
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    names = case.mechanism.species
    expected = set(names)
    if not names or '' in expected or len(expected) != len(names):
        raise ProtocolError('preprocess_failed', 'preprocess', 'invalid frozen effective roster')
    native = [[i for i, line in enumerate(lines) if marker.match(line)]
              for marker in (_SPECIES_MARKER, _REACTION_MARKER, _UNITS_MARKER)]
    summaries = [(i, m[1].upper(), int(m[2])) for i, line in enumerate(lines)
                 if (m := _SUMMARY.fullmatch(line))]
    summary_heads = [i for i, line in enumerate(lines) if _SUMMARY_TABLE.fullmatch(line)]
    summary_leads = sum(bool(_SUMMARY_LEAD.match(line)) for line in lines)
    if any(native):
        if not summary_leads and not summary_heads and all(len(matches) == 1 for matches in native):
            first, second, end = (matches[0] for matches in native)
            if (first < second < end and not any(_SUSPECT_INDEX.match(line) for line in lines[end + 1:])
                    and _native_table(lines, first, second, end, expected, reaction_count)):
                return
    elif len(summaries) == summary_leads == 2 and len(summary_heads) == 1:
        species, reactions = summaries
        head = summary_heads[0]
        end = [i for i, line in enumerate(lines) if line.strip().upper() == 'NO ERRORS FOUND']
        if (species[1:] == ('SPECIES', len(expected)) and reactions[1:] == ('REACTIONS', reaction_count)
                and len(end) == 1 and species[0] < reactions[0] < head < end[0]):
            rows = [re.fullmatch(r'\s*(\d+)\s+(\S+)\s*', line)
                    for line in lines[head + 1:end[0]] if line.strip()]
            if (len(rows) == len(expected) and all(rows)
                    and [int(row[1]) for row in rows] == list(range(1, len(expected) + 1))
                    and {row[2] for row in rows} == expected):
                return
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
        if not os.path.lexists(source):
            continue
        info = source.lstat()
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ProtocolError('output_incomplete', 'commit', name)
        checksum = file_hash(source)
        with source.open('rb') as stream, (target / name).open('xb') as out:
            shutil.copyfileobj(stream, out)
            out.flush()
            os.fsync(out.fileno())
        if file_hash(target / name) != checksum:
            raise ProtocolError('commit_failed', 'commit', name)
        records[name] = checksum
    return records


_QUARANTINE_CODES = {
    'job_not_drained', 'job_evidence_incomplete', 'evidence_write_failed', 'process_leak',
    'scratch_license_log', 'cleanup_failed', 'runtime_capture_cleanup_failed', 'stage_log_missing',
    'parent_environment_changed', 'installation_changed', 'runtime_tmp_unexpected',
}
_LICENSE_LOG = re.compile(r'ansyscl\.([a-z0-9_-]+)\.(\d+)\.\d+\.log', re.I)


def _runtime_tmp_status(runtime_tmp, pids):
    logs = []
    for entry in runtime_tmp.iterdir():
        if entry.is_symlink() or getattr(entry.lstat(), 'st_file_attributes', 0) & 0x400:
            return 'unexpected', logs
        if entry.is_dir() and entry.name == '.ansys':
            for path in entry.iterdir():
                match = _LICENSE_LOG.fullmatch(path.name)
                info = path.lstat()
                if (not match or match[1].casefold() != os.environ.get('COMPUTERNAME', '').casefold()
                        or int(match[2]) not in pids or not stat.S_ISREG(info.st_mode)
                        or getattr(info, 'st_file_attributes', 0) & 0x400):
                    return 'unexpected', logs
                logs.append(info.st_size)
            if not logs:
                entry.rmdir()
        elif entry.is_dir() and re.fullmatch(r'hsperfdata_[^/\\]+', entry.name) and not any(entry.iterdir()):
            entry.rmdir()
        else:
            return 'unexpected', logs
    if logs:
        return 'deferred_license_logs', logs
    runtime_tmp.rmdir()
    return 'cleaned', []


def _finish_scratch(directory, runtime_tmp, target, stages, pids, *, names=(), quarantine=False,
                    before_remove=None):
    outcome = {'scratch_cleaned': False, 'scratch_action': 'quarantined', 'runtime_tmp_state': 'retained',
               'artifacts': {}, 'cleanup_error': None}
    if quarantine or os.path.lexists(directory / '.ansys') or os.path.lexists(directory / 'runtime.env'):
        outcome['cleanup_error'] = 'scratch_quarantined'
        return outcome
    try:
        for stage, item in stages.items():
            if not item.get('launched'):
                continue
            if job_gate(item) or file_hash(target / f'stage-{stage}.json') != item.get('checkpoint_sha256'):
                raise ProtocolError('evidence_write_failed', 'commit')
        state, logs = _runtime_tmp_status(runtime_tmp, set(pids))
        outcome.update(runtime_tmp_state=state, runtime_tmp_deferred_logs=len(logs),
                       runtime_tmp_deferred_bytes=sum(logs), runtime_tmp_checked_utc=_utc(),
                       runtime_tmp_cleanup_owner='local_validation_owner' if logs else None)
        if state == 'unexpected':
            raise ProtocolError('runtime_tmp_unexpected', 'commit')
        outcome['artifacts'] = _archive(directory, target, names)
        if before_remove is not None:
            before_remove()
        atomic_json(target / 'cleanup-ready.json', {
            'artifacts': outcome['artifacts'], 'runtime_tmp_state': state,
            'checkpoint_sha256': {key: item.get('checkpoint_sha256') for key, item in stages.items()
                                  if item.get('launched')}, 'checked_utc': _utc(),
        })
    except (OSError, ProtocolError) as exc:
        outcome['cleanup_error'] = exc.code if isinstance(exc, ProtocolError) else 'archive_or_evidence_failed'
        return outcome
    try:
        shutil.rmtree(directory)
    except OSError as exc:
        outcome.update(cleanup_error='scratch_cleanup_failed', cleanup_os_error=exc.winerror if os.name == 'nt'
                       and hasattr(exc, 'winerror') else exc.errno)
    else:
        if os.path.lexists(directory):
            outcome['cleanup_error'] = 'scratch_cleanup_failed'
        else:
            outcome.update(scratch_action='removed', scratch_cleaned=True)
    return outcome



def _run_validation(case, *, options, mechanism, thermo, reaction_count, scratch_root,
                    archive_root, attempt_id, runtime_tmp, protected_roots=(), transport=None,
                    control=None, global_timeout=None, _stub_command=None, _stage_observer=None):
    """Internal non-production entry. A local trusted caller supplies an explicit installation.

    The private stub seam replaces only program execution arguments, never the
    environment setup, result checks, or Job ownership. No config can set it.
    """
    from ..config import _validate_chemkin_cli_options
    from ...workspace_identity import scratch_preflight

    start = time.monotonic()
    parent_environment = dict(os.environ)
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
    protected_roots = tuple(Path(path).resolve() for path in protected_roots)
    runtime_tmp = Path(runtime_tmp)
    if (not runtime_tmp.is_absolute() or not runtime_tmp.is_dir()
            or any(runtime_tmp.is_relative_to(path) or path.is_relative_to(runtime_tmp)
                   for path in (scratch_root, archive_root, *protected_roots))):
        raise ValueError('Invalid separate runtime_tmp')
    _scratch_root(runtime_tmp, (scratch_root, archive_root, *protected_roots), {})
    if any(runtime_tmp.iterdir()):
        raise ValueError('An attempt requires an empty private runtime_tmp')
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
    evidence.update(qualified=False, scratch_cleaned=False, runtime_tmp_state='retained')
    directory = None
    failure_code = None

    def launch(name, argv, env, outputs, *, diagnostic=None, required=None, key=None, validate=None):
        nonlocal stage
        stage = key or name
        run_stage(directory, target, evidence['stages'], stage, argv, env, outputs,
                  deadline, control, report=diagnostic, required=required, validate=validate,
                  observer=_stage_observer)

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
                        species_map=case.mechanism.species_map,
                        protected_roots=(archive_root, runtime_tmp, *protected_roots))
            if preview['code'] != 'ok':
                raise ProtocolError(preview['code'], stage, preview['reason'])
            directory = scratch_root / preview['preview_id']
            if len(str(directory)) > 64:
                raise ProtocolError('input_invalid', 'prepare', 'calculation directory too long')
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

            environment = _environment(installation, runtime, directory, launch, runtime_tmp=runtime_tmp)
            evidence['edition_observed'] = True
            evidence['environment_ready'] = True
            env_stage = evidence['stages']['environment']
            env_stage['runtime_version'] = {key: environment[key].strip() for key in _RELEASE_KEYS
                                            if key in environment}
            env_stage['license_user_environment_preserved'] = True
            persist_stage(target, 'environment', env_stage)
            program('preprocess', 'chem.exe', ['-i', 'chem.inp', '-o', 'chem.out', '-d', 'therm.dat'],
                    environment, ('chem.out', 'chem.asc'), diagnostic='chem.out',
                    required='NO ERRORS FOUND' if _stub_command else 'NO ERRORS FOUND ON INPUT:',
                    validate=lambda: _checked_chemistry(directory / 'chem.out', case, reaction_count))
            evidence['preprocessed_sha256'] = file_hash(directory / 'chem.asc')
            program('solve', MODEL_PROGRAMS[case.kind],
                    ['-i', 'reactor.inp', '-o', 'reactor.out', '-x', 'solution.zip', '-c', 'chem.asc'],
                    environment, ('reactor.out', 'solution.zip'), diagnostic='reactor.out', required=_SOLVE_DONE,
                    validate=lambda: _checked_zip(directory / 'solution.zip'))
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
            failure_code = code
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

        evidence['parent_environment_unchanged'] = dict(os.environ) == parent_environment
        evidence['parent_environment_diff_count'] = sum(
            parent_environment.get(key) != os.environ.get(key) for key in parent_environment.keys() | os.environ.keys())
        if directory is not None:
            pids = {pid for item in evidence['stages'].values()
                    for pid in (item.get('job') or {}).get('observed_pids', ())}
            raw = options['retain_raw']
            names = (*_INPUTS, *_RAW, 'mole.ckcsv') if raw == 'all' or raw == 'failed' and result.status != 'success' else _INPUTS
            if result.status == 'success':
                names = (*names, 'trajectory.h5')
            prospective = replace(result, history_path=str(target / 'trajectory.h5')) if result.status == 'success' else result
            try:
                atomic_json(target / 'case-before-cleanup.json', asdict(prospective))
            except OSError:
                evidence['scratch_action'] = 'quarantined'
                raise ProtocolError('evidence_write_failed', 'commit') from None
            finalized = _finish_scratch(
                directory, runtime_tmp, target, evidence['stages'], pids, names=names,
                quarantine=failure_code in _QUARANTINE_CODES or not evidence['parent_environment_unchanged'],
                before_remove=(lambda: checkpoint(deadline, control, 'commit')) if result.status == 'success' else None)
            evidence.update(finalized)
            if not finalized['scratch_cleaned'] and failure_code is None:
                code = finalized['cleanup_error']
                result = CaseResult(case.id, 'solver_failed', reason=f'commit: {code}',
                                    metadata={'reason_code': code, 'stage': 'commit'})
            elif result.status == 'success':
                result = replace(result, history_path=str(target / 'trajectory.h5'))
        if result.status == 'success':
            evidence['stages']['commit'] = {'state': 'ok'}
        for item in evidence['stages'].values():
            if item.get('job'):
                item['job'].pop('close_error', None)
        atomic_json(target / 'case.json', asdict(result))
        evidence['case_sha256'] = file_hash(target / 'case.json')
        evidence['status'] = result.status
        atomic_json(target / 'receipt.json', evidence)
    return result

