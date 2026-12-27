"""One disposable native process per request, with bounded cancellation."""
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import psutil


class NativeExecutionError(RuntimeError):
    def __init__(self, reason_code, message, *, returncode=None, logs=''):
        super().__init__(message)
        self.reason_code, self.returncode, self.logs = reason_code, returncode, logs


def child_environment(options):
    env = os.environ.copy()
    if options.get('version'):
        env['PYCK_CHEMKIN_VER'] = options['version']
    if options.get('ansys_dir'):
        env[f"ANSYS{options['version']}_DIR"] = options['ansys_dir']
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    source = str(Path(__file__).resolve().parents[3])
    env['PYTHONPATH'] = source + os.pathsep + env.get('PYTHONPATH', '')
    return env


def stop_owned_process(process):
    """Terminate only this Popen and descendants, never by executable name."""
    try:
        parent = psutil.Process(process.pid)
        descendants = parent.children(recursive=True)
        for child in descendants:
            try:
                child.terminate()
            except psutil.Error:
                pass
        parent.terminate()
        _, alive = psutil.wait_procs([*descendants, parent], timeout=2)
        for child in alive:
            try:
                child.kill()
            except psutil.Error:
                pass
    except psutil.Error:
        if process.poll() is None:
            process.kill()
    process.wait(timeout=5)


_CHILD = '''
import json, pathlib, sys, traceback
request=json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
response=pathlib.Path(sys.argv[2])
try:
    from pyteck.respecth.backends import native
    action=request["action"]
    if action == "probe": result=native.probe()
    elif action == "preprocess": result=native.preprocess(request["payload"], str(pathlib.Path.cwd()))
    elif action == "run_case": result=native.run_case(request["payload"], str(pathlib.Path.cwd()))
    elif action == "rop":
        from pyteck.respecth.backends.rop import native_rop
        result=native_rop(request["payload"], str(pathlib.Path.cwd()))
    elif action == "sensitivity":
        from pyteck.respecth.backends.native_diagnostics import run_analysis
        result=run_analysis(request["payload"], str(pathlib.Path.cwd()))
    else: raise ValueError("Unknown native action")
    from dataclasses import asdict, is_dataclass
    if is_dataclass(result): result=asdict(result)
    data={"ok":True,"result":result}
except BaseException as exc:
    traceback.print_exc()
    code=getattr(exc,"reason_code",None)
    if code is None:
        text=str(exc).lower()
        code="license_error" if "licens" in text else "native_error"
    data={"ok":False,"reason_code":code,"reason":str(exc) or type(exc).__name__,"type":type(exc).__name__}
temporary=response.with_suffix(".tmp")
temporary.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding="utf-8")
temporary.replace(response)
'''


def _local_inputs(payload, action, work):
    data = deepcopy(payload)
    if action == 'preprocess':
        inputs = data
    elif action == 'run_case':
        inputs = data['mechanism']['provenance']['backend_inputs']['chemkin']
    elif action in {'rop', 'sensitivity'}:
        inputs = data['case']['mechanism']['provenance']['backend_inputs']['chemkin']
    else:
        return data
    for name in ('chem', 'therm', 'tran'):
        entry = inputs.get(name)
        if not entry:
            continue
        source = Path(entry['path'] if isinstance(entry, dict) else entry)
        target = work / (name + source.suffix)
        shutil.copy2(source, target)
        if isinstance(entry, dict):
            entry['path'] = str(target)
        else:
            inputs[name] = str(target)
    return data


def run_native(action, payload, options, directory, timeout=30, cancel_file=None):
    """Execute native API in an ASCII temp cwd; retain logs outside that cwd."""
    destination = Path(directory).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    attempt = destination / ('native-' + action + '-' + uuid.uuid4().hex[:10])
    attempt.mkdir()
    if cancel_file and Path(cancel_file).exists():
        raise NativeExecutionError('cancelled', 'Cancellation requested', logs=str(attempt))
    with tempfile.TemporaryDirectory(prefix='pyteck-ck-') as tmp:
        work = Path(tmp)
        if not str(work).isascii():
            raise NativeExecutionError('working_directory', 'System temporary directory must support ASCII native paths')
        request, response = work/'request.json', work/'response.json'
        data = _local_inputs(payload, action, work)
        request.write_text(json.dumps({'action':action, 'payload':data}, ensure_ascii=False), encoding='utf-8')
        started = time.monotonic()
        with (attempt/'stdout.log').open('wb') as stdout, (attempt/'stderr.log').open('wb') as stderr:
            process = subprocess.Popen([sys.executable, '-c', _CHILD, str(request), str(response)],
                cwd=work, env=child_environment(options), stdout=stdout, stderr=stderr,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            error = None
            while process.poll() is None:
                from ..memory_control import pressure_reason
                memory_reason = pressure_reason()
                if memory_reason:
                    error = ('memory_limit', memory_reason)
                if not error and cancel_file and Path(cancel_file).exists():
                    error = ('cancelled', 'Cancellation requested during Chemkin solve')
                elif time.monotonic()-started > timeout:
                    error = ('timeout', f'Chemkin request exceeded {timeout:g} seconds')
                if error:
                    stop_owned_process(process)
                    break
                time.sleep(.1)
        # Preserve only diagnostics, not all native transient files.
        for path in work.iterdir():
            if path.is_file() and path.suffix.lower() in {'.log', '.out', '.sum', '.ckcsv'}:
                shutil.copy2(path, attempt/path.name)
        if error:
            raise NativeExecutionError(*error, returncode=process.returncode, logs=str(attempt))
        if process.returncode != 0:
            raise NativeExecutionError('native_crash', f'Native process exited with code {process.returncode}',
                                       returncode=process.returncode, logs=str(attempt))
        try:
            envelope = json.loads(response.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise NativeExecutionError('invalid_response', 'Native process did not return valid JSON', logs=str(attempt)) from exc
        if not envelope.get('ok'):
            raise NativeExecutionError(envelope.get('reason_code', 'native_error'),
                envelope.get('reason', 'Native execution failed'), returncode=process.returncode, logs=str(attempt))
        result = envelope['result']
        if isinstance(result, dict):
            artifacts = result.pop('_artifacts', {})
            if not isinstance(artifacts, dict):
                raise NativeExecutionError('invalid_response', 'Invalid artifact manifest', logs=str(attempt))
            for key, value in artifacts.items():
                source = Path(value).resolve()
                if not source.is_relative_to(work) or not source.is_file() or source.is_symlink():
                    raise NativeExecutionError('invalid_response', 'Native artifact escaped working directory', logs=str(attempt))
                target = attempt / source.name
                shutil.copy2(source, target)
                result[key] = str(target)
            history = result.get('history_path')
            if history:
                source = Path(history).resolve()
                if not source.is_relative_to(work) or not source.is_file():
                    raise NativeExecutionError('invalid_response', 'Native history escaped its working directory', logs=str(attempt))
                target = destination/source.name
                shutil.copy2(source, target)
                result['history_path'] = str(target)
            if result.get('summaryfile'):
                source = Path(result['summaryfile'])
                if source.is_file() and source.resolve().is_relative_to(work):
                    shutil.copy2(source, attempt/source.name)
                    result['summaryfile'] = str(attempt/source.name)
            result['_execution'] = {'logs':str(attempt), 'returncode':process.returncode,
                                    'elapsed_seconds':time.monotonic()-started}
        return result


def simulate_chemkin(case, output=None, cancel_file=None):
    from ..models import CaseResult, case_from_dict
    if isinstance(case, dict):
        case = case_from_dict(case)
    directory = Path(output or '.').resolve()/'cache'
    options = case.config.get('chemkin', {})
    try:
        result = run_native('run_case', asdict(case), options, directory,
                            options.get('timeout_seconds', 1800), cancel_file)
        execution = result.pop('_execution', {})
        result.setdefault('metadata', {}).update(execution, backend='chemkin')
        return CaseResult(**result)
    except NativeExecutionError as exc:
        return CaseResult(case.id, 'cancelled' if exc.reason_code=='cancelled' else 'solver_failed',
            reason=str(exc), metadata={'backend':'chemkin', 'reason_code':exc.reason_code,
                                      'returncode':exc.returncode, 'logs':exc.logs})
