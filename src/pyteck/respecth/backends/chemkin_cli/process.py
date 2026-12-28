"""Execute one stage through the same OS-owned calculation Job as solver slots."""

from concurrent.futures import Future, TimeoutError
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from uuid import uuid4

from ...atomic_io import atomic_json
from ...models import file_hash
from ...slot_worker import SlotWorker, WorkerLost
from ...task_executor import TaskIdentity


class ProtocolError(ValueError):
    def __init__(self, code, stage, detail=''):
        self.code = code
        self.stage = stage
        self.detail = detail
        super().__init__(f'{stage}: {code}' + (f' ({detail})' if detail else ''))


STAGE_ERRORS = {'environment': 'environment_failed', 'preprocess': 'preprocess_failed',
                'solve': 'solver_failed', 'export': 'export_failed'}
_LICENSE = re.compile(r'license[^\r\n]{0,120}(?:denied|failed|unavailable|not available|expired|error)'
                      r'|(?:cannot|unable to|failed to) (?:check ?out|obtain)[^\r\n]{0,90}license'
                      r'|flex(?:lm|net)[^\r\n]{0,40}error', re.I)
_FAILED = re.compile(r'^\s*(?:\*+\s*)?(?:FATAL|ERROR(?:\b|:)|ABORT(?:ED)?\b)'
                     r'|TASK INTERRUPTED|DID NOT CONVERGE|FAILED TO CONVERGE|NO CONVERGENCE', re.I | re.M)


def failure_code(stage, returncode, text):
    stage = stage.removesuffix('_mass')
    if _LICENSE.search(text):
        return 'license_error'
    if stage == 'solve' and re.search(r'TASK INTERRUPTED|CONVERG', text, re.I) and _FAILED.search(text):
        return 'not_converged'
    if returncode or _FAILED.search(text):
        return STAGE_ERRORS[stage]
    return None


def expect_absent(directory, names, stage='export'):
    for name in names:
        if os.path.lexists(directory / name):
            raise ProtocolError('stale_output', stage, name)


def checked_output(directory, name, stage, launched_ns=None):
    path = directory / name
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
                or not info.st_size):
            raise ValueError()
    except (OSError, ValueError):
        raise ProtocolError('output_incomplete', stage, name) from None
    if launched_ns is not None and info.st_mtime_ns < launched_ns:
        raise ProtocolError('stale_output', stage, name)
    return path


def _invoke(_, argv, directory, environment, stage):
    """Run only inside the SlotWorker created for this stage."""
    from psutil import Process

    known = [os.getpid(), *(proc.pid for proc in Process().parents())]
    directory = Path(directory)
    with (directory / f'{stage}.stdout').open('xb') as out, (directory / f'{stage}.stderr').open('xb') as err:
        with subprocess.Popen(argv, cwd=directory, env=environment,
                              stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
            return process.wait(), known, process.pid


def checkpoint(deadline, cancel, stage):
    control = cancel() if cancel else None
    if control:
        raise ProtocolError('skipped' if control == 'skip' else 'cancelled', stage)
    if time.monotonic() >= deadline:
        raise ProtocolError('timeout', stage)


def execute(argv, directory, environment, stage, deadline, cancel, receipt):
    checkpoint(deadline, cancel, stage)
    if not argv or not Path(argv[0]).is_absolute():
        raise ProtocolError(STAGE_ERRORS[stage.removesuffix('_mass')], stage, 'absolute executable required')
    worker = SlotWorker()
    result = Future()
    token = uuid4().hex
    identity = TaskIdentity(0, 1, token, directory.name, token)
    job = {'cause': 'shutdown', 'forced': False}
    receipt['job'] = job
    started = time.monotonic()
    observed_pids = set()

    def complete(value, error):
        if error is None:
            result.set_result(value)
        else:
            result.set_exception(error)

    try:
        receipt['launched'] = True
        worker.send(identity, _invoke, None, (argv, str(directory), environment, stage), None, complete)
        while True:
            checkpoint(deadline, cancel, stage)
            if worker.launch_done.is_set() and hasattr(worker.group, 'member_pids'):
                observed_pids.update(worker.group.member_pids())
            try:
                exitcode, ancestry, executable_pid = result.result(timeout=min(.05, max(0, deadline - time.monotonic())))
                checkpoint(deadline, cancel, stage)
                receipt['exitcode'] = exitcode
                break
            except TimeoutError:
                continue
    except ProtocolError as exc:
        job['cause'] = {'timeout': 'timeout', 'skipped': 'skip'}.get(exc.code, 'cancel_timeout')
        raise
    except WorkerLost:
        job['cause'] = 'worker_crash'
        raise ProtocolError('process_crash', stage) from None
    except (OSError, RuntimeError):
        job['cause'] = 'worker_error'
        raise ProtocolError(STAGE_ERRORS[stage.removesuffix('_mass')], stage, 'launch failed') from None
    finally:
        try:
            worker.retire(job)
        except (RuntimeError, OSError):
            raise ProtocolError('cleanup_failed', stage) from None
        finally:
            observed_pids.update(job.get('member_pids_before', ()))
            job['observed_pids'] = sorted(observed_pids)
            receipt['elapsed_seconds'] = time.monotonic() - started

    job['executable_pid'] = executable_pid
    job['observed_pids'] = sorted(observed_pids | {executable_pid})
    job['worker_chain'] = [pid for pid in ancestry if pid in job.get('member_pids_before', ())]
    return exitcode


def _plain_log(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400


def inspect_logs(directory, stage, exitcode, receipt, *, report=None, required=None, launched_ns=None):
    """Check trusted output paths, retaining digests and error precedence."""
    paths = [directory / f'{stage}.stdout', directory / f'{stage}.stderr']
    report_error = None
    if report is not None:
        try:
            if required is not None:
                checked_output(directory, report.name, stage, launched_ns)
            elif os.path.lexists(report) and not _plain_log(report):
                raise ProtocolError('output_incomplete', stage, report.name)
        except ProtocolError as exc:
            report_error = exc
        else:
            if os.path.lexists(report):
                paths.append(report)
    receipt['logs'] = {}
    missing_channels = [path.name for path in paths[:2] if not _plain_log(path)]
    code = None
    matched = False
    for path in paths:
        if not _plain_log(path):
            continue
        receipt['logs'][path.name] = {'sha256': file_hash(path), 'bytes': path.stat().st_size}
        with path.open('rb') as stream:
            encoding = 'utf-16-le' if b'\0' in stream.read(128) else 'utf-8-sig'
        with path.open(encoding=encoding, errors='replace') as stream:
            for line in stream:
                line = line.strip().lstrip('\ufeff')
                line_code = failure_code(stage, 0, line)
                if line_code and code != 'license_error':
                    code = line_code
                if path == report and required is not None and line.upper() == required:
                    matched = True
    receipt['completion_marker'] = required if matched else None
    receipt['license_error'] = code == 'license_error'
    if code:
        raise ProtocolError(code, stage)
    if exitcode:
        error = 'process_crash' if exitcode < 0 or exitcode >= 0xC0000000 else STAGE_ERRORS[stage.removesuffix('_mass')]
        raise ProtocolError(error, stage)
    if report_error is not None:
        raise report_error
    if missing_channels:
        raise ProtocolError('stage_log_missing', stage, missing_channels[0])
    if required is not None and not matched:
        raise ProtocolError('not_converged' if stage == 'solve' else STAGE_ERRORS[stage.removesuffix('_mass')], stage)
    job = receipt.get('job') or {}
    descendants = set(job.get('member_pids_before', ())) - set(job.get('worker_chain', ()))
    if descendants and job.get('forced'):
        raise ProtocolError('process_leak', stage)


def _utc():
    return datetime.now(timezone.utc).isoformat()


def job_gate(item):
    job = item.get('job') or {}
    zeros = ('members_after', 'handles_after', 'pipe_fds_after')
    for key in zeros:
        if type(job.get(key)) is int and job[key] != 0:
            return 'job_not_drained'
    if job.get('pipe_thread_alive') is True:
        return 'job_not_drained'
    if (item.get('exitcode') == 0 and job.get('forced') is True and job.get('cause') == 'shutdown'
            and set(job.get('member_pids_before', ())) - set(job.get('worker_chain', ()))):
        return 'process_leak'
    if (job.get('verified') is not True or job.get('job_handle_inheritable') is not False
            or job.get('pipe_thread_alive') is not False or type(job.get('forced')) is not bool
            or not job.get('cause') or type(item.get('elapsed_seconds')) not in (int, float)
            or any(type(job.get(key)) is not int for key in (*zeros, 'members_before', 'handles_before'))):
        return 'job_evidence_incomplete'
    return None


def persist_stage(target, stage, item):
    path = target / f'stage-{stage}.json'
    record = {key: value for key, value in item.items() if key != 'checkpoint_sha256'}
    if record.get('job'):
        record['job'] = {key: value for key, value in record['job'].items() if key != 'close_error'}
    try:
        atomic_json(path, record)
        item['checkpoint_sha256'] = file_hash(path)
    except OSError as exc:
        item.pop('checkpoint_sha256', None)
        item['checkpoint_error'] = getattr(exc, 'winerror', None) or exc.errno
        raise ProtocolError('evidence_write_failed', stage) from None


def run_stage(directory, target, stages, stage, argv, env, outputs, deadline, control, *,
              report=None, required=None, validate=None, observer=None):
    """Publish the retirement evidence before inspecting any solver results."""
    checkpoint(deadline, control, stage)
    expect_absent(directory, (*outputs, f'{stage}.stdout', f'{stage}.stderr'), stage)
    item = stages[stage] = {
        'state': 'running', 'launched': False, 'start_utc': _utc(), 'end_utc': None,
        'exitcode': None, 'elapsed_seconds': None, 'job': None, 'logs': {},
        'completion_marker': None, 'license_error': None,
    }
    persist_stage(target, stage, item)
    started_ns = time.time_ns()
    before = dict(os.environ)
    problem = None
    try:
        exitcode = execute(argv, directory, env, stage, deadline, control, item)
        item['exitcode'] = exitcode
    except (ProtocolError, OSError, RuntimeError) as exc:
        problem = exc if isinstance(exc, ProtocolError) else ProtocolError('stage_failed', stage)
        item['execution_error'] = problem.code
    finally:
        item['end_utc'] = _utc()
        count = sum(before.get(k) != os.environ.get(k) for k in before.keys() | os.environ.keys())
        item.update(state='retired', parent_environment_unchanged=count == 0, parent_environment_diff_count=count)
        persist_stage(target, stage, item)

    try:
        try:
            if item['launched'] or problem is None:
                inspect_logs(directory, stage, item['exitcode'], item,
                             report=directory / report if report else None,
                             required=required, launched_ns=started_ns)
        except ProtocolError as exc:
            if exc.code == 'license_error' or problem is None:
                problem = exc
        gate = job_gate(item) if item['launched'] or problem is None else None
        if gate:
            item['job_gate_error'] = gate
        if gate and (problem is None or problem.code != 'license_error'):
            raise ProtocolError(gate, stage)
        if not item['parent_environment_unchanged']:
            raise ProtocolError('parent_environment_changed', stage)
        if os.path.lexists(directory / '.ansys'):
            item['scratch_license_log'] = True
            if not problem or problem.code != 'license_error':
                raise ProtocolError('scratch_license_log', stage)
        if problem is not None:
            raise problem
        if type(item['exitcode']) is not int:
            raise ProtocolError('job_evidence_incomplete', stage)
        for output in outputs:
            if output != report:
                checked_output(directory, output, stage, started_ns)
        if validate is not None:
            validate()
        item['state'] = 'ok'
    except (ProtocolError, OSError) as exc:
        item['state'] = exc.code if isinstance(exc, ProtocolError) else 'stage_failed'
        raise
    finally:
        persist_stage(target, stage, item)
        if observer is not None and item['launched']:
            try:
                observer(stage, directory, item)
            except (OSError, ValueError) as exc:
                item['observer_error'] = exc.code if isinstance(exc, ProtocolError) else type(exc).__name__
                if item['state'] != 'ok':
                    persist_stage(target, stage, item)
                else:
                    item['state'] = exc.code if isinstance(exc, ProtocolError) else 'evidence_write_failed'
                    persist_stage(target, stage, item)
                    raise ProtocolError(item['state'], stage) from None
    return item['exitcode']

