"""Execute one stage through the same OS-owned calculation Job as solver slots."""

from concurrent.futures import Future, TimeoutError
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from uuid import uuid4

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
        process = subprocess.run(argv, cwd=directory, env=environment,
                              stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return process.returncode, known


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
    job = {'cause': 'shutdown'}
    receipt['job'] = job
    started = time.monotonic()

    def complete(value, error):
        if error is None:
            result.set_result(value)
        else:
            result.set_exception(error)

    try:
        worker.send(identity, _invoke, None, (argv, str(directory), environment, stage), None, complete)
        while True:
            checkpoint(deadline, cancel, stage)
            try:
                exitcode, ancestry = result.result(timeout=min(.05, max(0, deadline - time.monotonic())))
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
            receipt['elapsed_seconds'] = time.monotonic() - started

    job['worker_chain'] = [pid for pid in ancestry if pid in job.get('member_pids_before', ())]
    return exitcode


def inspect_logs(directory, stage, exitcode, receipt, *, report=None, required=None):
    """Keep log digests plus classified evidence, without exporting native log text."""
    from ...models import file_hash

    paths = [directory / f'{stage}.stdout', directory / f'{stage}.stderr']
    if report is not None:
        paths.append(report)
    receipt['logs'] = {}
    code = None
    matched = required is None
    for path in paths:
        receipt['logs'][path.name] = {'sha256': file_hash(path), 'bytes': path.stat().st_size}
        with path.open('rb') as stream:
            encoding = 'utf-16-le' if b'\0' in stream.read(128) else 'utf-8-sig'
        with path.open(encoding=encoding, errors='replace') as stream:
            for line in stream:
                line_code = failure_code(stage, 0, line)
                if line_code and (code != 'license_error'):
                    code = line_code
                if path == report and required is not None and required in line.upper():
                    matched = True
    if code is None and exitcode:
        code = 'process_crash' if exitcode < 0 or exitcode >= 0xC0000000 else STAGE_ERRORS[stage.removesuffix('_mass')]
    if code is None and not matched:
        code = 'not_converged' if stage == 'solve' else STAGE_ERRORS[stage]
    if code:
        raise ProtocolError(code, stage)
    job = receipt['job']
    descendants = set(job.get('member_pids_before', ())) - set(job.get('worker_chain', ()))
    if descendants and job.get('forced'):
        raise ProtocolError('process_leak', stage)

