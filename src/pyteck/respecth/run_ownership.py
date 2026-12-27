"""Read persistent writer ownership without changing locks or saved results."""
import json
from contextlib import contextmanager
import os
from pathlib import Path
import threading
import psutil


def run_owner(output):
    if not output:
        return {'active': False, 'thread': None, 'unknown': False}
    lock=Path(output)/'run.lock'
    try:
        data=json.loads(lock.read_text(encoding='utf-8'))
        pid=int(data['pid']);identity=int(data['thread'])
        if pid==os.getpid():
            thread=next((t for t in threading.enumerate() if t.ident==identity and t.is_alive()),None)
            return {'active':thread is not None,'thread':thread,'unknown':False}
        birth = data.get('born')
        if birth is None:
            alive = psutil.pid_exists(pid)
        else:
            try:
                alive = psutil.Process(pid).create_time() == birth
            except psutil.NoSuchProcess:
                alive = False
            except psutil.AccessDenied:
                return {'active': True, 'thread': None, 'unknown': True}
        return {'active':alive,'thread':None,'unknown':False}
    except FileNotFoundError:
        return {'active':False,'thread':None,'unknown':False}
    except (OSError,ValueError,KeyError,TypeError):
        # A lock can be observed between exclusive creation and writing its owner.
        return {'active':True,'thread':None,'unknown':True}


def restore_run_state(state, output):
    """Reconnect a refreshed session to its existing background writer."""
    owner=run_owner(output)
    worker=state.get('worker')
    active=owner['active'] or bool(worker and worker.is_alive())
    if owner['active']:
        state['output']=str(Path(output).resolve())
        if owner['thread'] is not None:
            state['worker']=owner['thread']
    return active


_executors = {}
_executor_lock = threading.Lock()


@contextmanager
def register_executor(output, executor):
    """Bind controls to the L2 executor in this process."""
    output = Path(output).resolve()
    with _executor_lock:
        if output in _executors:
            raise RuntimeError('This output already has an active calculation attempt')
        _executors[output] = executor
    try:
        yield
    finally:
        with _executor_lock:
            del _executors[output]


def _executor(output, run_id, attempt_id):
    from .workspace_protocol import WorkspaceError, identifier
    if not output or not identifier(run_id) or not identifier(attempt_id):
        return None  # Transitional callers have no control authority.
    output = Path(output).resolve()
    with _executor_lock:
        executor = _executors.get(output)
    if executor is not None:
        return executor
    try:
        manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    if manifest.get('attempt_id') and (run_id, attempt_id) != (
            manifest.get('run_id'), manifest['attempt_id']):
        raise WorkspaceError('AttemptStale', phase='control')
    return None


def cancel_run(output, *, run_id=None, attempt_id=None):
    executor = _executor(output, run_id, attempt_id)
    return bool(executor and executor.cancel(run_id=run_id, attempt_id=attempt_id))


def request_skip_case(output, case_id, *, run_id=None, attempt_id=None,
                      task_id=None, run_created_utc=None):
    executor = _executor(output, run_id, attempt_id)
    return bool(executor and executor.skip_case(
        run_id=run_id, attempt_id=attempt_id, task_id=task_id, case_id=case_id))
