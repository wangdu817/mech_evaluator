"""One calculation at a time per contained, generation-bound slot."""
from concurrent.futures import Future
from dataclasses import dataclass
import math
from pathlib import Path
from queue import Queue
import threading
import time
from types import SimpleNamespace
import uuid

from .models import CaseResult
from .slot_worker import SlotWorker, WorkerLost
from .workspace_protocol import WorkspaceError, identifier


@dataclass(frozen=True)
class TaskIdentity:
    slot_id: int
    generation: int
    run_id: str
    attempt_id: str
    task_id: str


@dataclass
class _Task:
    identity: TaskIdentity
    case_id: str
    future: Future
    started: float
    cancel_file: Path | None = None


@dataclass
class _Slot:
    id: int
    generation: int = 0
    worker: object = None
    task: _Task | None = None
    completed: int = 0
    retiring: bool = False
    quarantined: bool = False


class SubmissionClosed(RuntimeError):
    pass


class TaskExecutor:
    """Supervise warm process slots. A single owner disposes every generation."""

    def __init__(self, max_workers, mp_context=None, timeout_seconds=7200, *,
                 run_id=None, attempt_id=None, worker_factory=SlotWorker,
                 clock=time.monotonic, record_control=None):
        if (isinstance(timeout_seconds, bool) or not math.isfinite(timeout_seconds)
                or timeout_seconds <= 0):
            raise ValueError('task_timeout_seconds must be a finite positive number')
        if max_workers < 1:
            raise ValueError('At least one calculation slot is required')
        self.run_id = uuid.uuid4().hex if run_id is None else run_id
        self.attempt_id = uuid.uuid4().hex if attempt_id is None else attempt_id
        if not identifier(self.run_id) or not identifier(self.attempt_id):
            raise ValueError('Invalid calculation attempt identity')
        self.slots = [_Slot(index) for index in range(max_workers)]
        self.timeout = timeout_seconds
        self.clock = clock
        self.factory = worker_factory
        self.record_control = record_control
        self.changed = threading.Condition(threading.RLock())
        self.accepting = True
        self.cancel_started = None
        self.cancel_timer = None
        self.closed = False
        self.recycles = 0
        self.retired = []
        self.cleanup_errors = []
        self.retirement_evidence = []
        self._notifications = threading.local()
        self._retire_queue = Queue()
        self._retirement_owner = threading.Thread(
            target=self._retire_worker, name='calculation-retirement', daemon=True)
        self._retirement_owner.start()

    @property
    def owned_processes(self):
        with self.changed:
            processes = {}
            for slot in self.slots:
                if slot.worker is None or slot.retiring or slot.quarantined:
                    continue
                pid = slot.worker.worker_pid or slot.worker.group.pid
                if pid:
                    processes[pid] = SimpleNamespace(pid=pid, exitcode=None)
            return processes

    @property
    def _processes(self):
        """Read-only compatibility view of controlled processes."""
        return self.owned_processes

    def _validate_attempt(self, run_id, attempt_id):
        if not identifier(run_id) or not identifier(attempt_id):
            raise WorkspaceError('InvalidRequest', phase='control')
        if (run_id, attempt_id) != (self.run_id, self.attempt_id):
            raise WorkspaceError('AttemptStale', phase='control')

    def _retire_locked(self, slot, cause, task=None):
        if slot.worker is None or slot.retiring or slot.quarantined:
            return
        slot.retiring = True
        self.retired.append(slot.id)
        self._retire_queue.put((slot, slot.worker, slot.generation, cause, task))

    def _retire_worker(self):
        while True:
            request = self._retire_queue.get()
            if request is None:
                return
            slot, worker, generation, cause, task = request
            started = time.monotonic()
            evidence = dict(slot_id=slot.id, generation=generation, cause=cause, forced=False)
            if task is not None:
                try:
                    self._signal(task)
                except OSError as error:
                    evidence['cooperative_stop_error'] = str(error)
            try:
                worker.retire(evidence)
            except Exception as error:
                evidence['error'] = str(error)
            evidence['seconds'] = time.monotonic() - started
            with self.changed:
                if 'error' in evidence:
                    slot.quarantined = True
                    self.cleanup_errors.append(evidence)
                else:
                    slot.worker = None
                    if cause == 'recycle':
                        self.recycles += 1
                slot.retiring = False
                self.retired.remove(slot.id)
                self.retirement_evidence.append(evidence)
                self.changed.notify_all()

    def _cleanup_retired(self):
        if getattr(self._notifications, 'active', False):
            return
        with self.changed:
            self.changed.wait_for(lambda: not self.retired)

    @property
    def capacity(self):
        with self.changed:
            if all(slot.quarantined for slot in self.slots):
                raise RuntimeError(f'All calculation slots are isolated: {self.cleanup_errors}')
            return sum(not (slot.task or slot.retiring or slot.quarantined) for slot in self.slots)

    def submit(self, function, case, *args, prepare=None):
        """Reserve a slot, persist intent with prepare, then deliver exactly once."""
        with self.changed:
            while True:
                if not self.accepting:
                    raise SubmissionClosed('Calculation attempt is closed to submissions')
                slot = next((slot for slot in self.slots
                             if not (slot.task or slot.retiring or slot.quarantined)), None)
                if slot is not None:
                    if slot.worker is not None and slot.completed >= 8:
                        self._retire_locked(slot, 'recycle')
                        continue
                    break
                if not self.retired or getattr(self._notifications, 'active', False):
                    if all(slot.quarantined for slot in self.slots):
                        raise RuntimeError(f'All calculation slots are isolated: {self.cleanup_errors}')
                    raise RuntimeError('All task workers are busy')
                self.changed.wait()
            new_worker = slot.worker is None
            identity = TaskIdentity(slot.id, slot.generation + int(new_worker),
                                    self.run_id, self.attempt_id, uuid.uuid4().hex)
            future = Future()
            future.identity = identity
            future.set_running_or_notify_cancel()
            task = _Task(identity, case['id'], future, self.clock())
            event = None
            if prepare is not None:
                args, task.cancel_file, event = prepare(identity)
            if new_worker:
                slot.worker = self.factory()
                slot.generation = identity.generation
                slot.completed = 0
            slot.task = task
            slot.worker.send(identity, function, case, args, event,
                             lambda result, error: self._completed(slot, task, result, error))
            return future

    @staticmethod
    def _terminal(task, status, code, reason, **metadata):
        return CaseResult(task.case_id, status, reason=reason,
                          metadata={'reason_code': code, **metadata})

    def _timeout_result(self, task, elapsed):
        return self._terminal(task, 'solver_failed', 'task_timeout',
                              f'单个任务运行超时：已运行 {elapsed:.1f} 秒，超过上限 '
                              f'{self.timeout:g} 秒；已跳过，继续后续工况。',
                              elapsed_seconds=elapsed, task_timeout_seconds=self.timeout)

    def _settle_locked(self, slot, task, cause=None):
        if slot.task is not task or slot.generation != task.identity.generation:
            return False
        slot.task = None
        if cause is not None:
            self._retire_locked(slot, cause, task)
        else:
            slot.completed += 1
        return True

    @staticmethod
    def _signal(task):
        if task.cancel_file is not None:
            task.cancel_file.touch()

    def _publish(self, task, result, error=None):
        previous = getattr(self._notifications, 'active', False)
        self._notifications.active = True
        try:
            if error is None:
                task.future.set_result(result)
            else:
                task.future.set_exception(error)
        finally:
            self._notifications.active = previous

    def _deadline_result(self, task, now):
        if self.cancel_started is not None and now - self.cancel_started >= 30:
            return 'cancel_timeout', self._terminal(task, 'cancelled', 'user_cancelled',
                                                    '取消等待超时，已停止工况进程。')
        elapsed = now - task.started
        if elapsed >= self.timeout:
            return 'timeout', self._timeout_result(task, elapsed)
        return None, None

    def _completed(self, slot, task, result, error):
        with self.changed:
            cause, deadline_result = self._deadline_result(task, self.clock())
            if cause is not None:
                result, error = deadline_result, None
            elif isinstance(error, WorkerLost):
                cause = 'binding_or_startup_failure' if error.before_delivery else 'worker_crash'
                code = error.exitcode
                detail = f'0x{code & 0xffffffff:08X}' if code is not None else '未知'
                result = self._terminal(task, 'solver_failed', cause,
                                        f'计算工作进程异常退出（退出码 {detail}）：{error}',
                                        worker_exitcodes=[] if code is None else [code],
                                        indeterminate=not error.before_delivery)
                error = None
            elif error is not None:
                cause = 'worker_error'
            if not self._settle_locked(slot, task, cause):
                return
        self._publish(task, result, error)

    def _finish_stops(self, terminals):
        for task, result in terminals:
            self._publish(task, result)

    def expire_tasks(self, *, wait=True):
        now = self.clock()
        terminals = []
        with self.changed:
            for slot in self.slots:
                task = slot.task
                if task is None:
                    continue
                cause, result = self._deadline_result(task, now)
                if cause is None:
                    continue
                self._settle_locked(slot, task, cause)
                terminals.append((task, result))
        self._finish_stops(terminals)
        if terminals and wait:
            self._cleanup_retired()

    def recycle_idle(self):
        with self.changed:
            for slot in self.slots:
                if slot.task is None:
                    self._retire_locked(slot, 'memory_recycle')
        self._cleanup_retired()

    def cancel(self, *, run_id, attempt_id):
        """Stop dispatch immediately and request cooperative cancellation."""
        with self.changed:
            self._validate_attempt(run_id, attempt_id)
            if self.closed or self.cancel_started is not None:
                return False
            if self.record_control:
                self.record_control('cancel', None, None)
            self.accepting = False
            self.cancel_started = self.clock()
            tasks = [slot.task for slot in self.slots if slot.task is not None]
            if tasks:
                self.cancel_timer = threading.Timer(30, self.expire_tasks, kwargs={'wait': False})
                self.cancel_timer.daemon = True
                self.cancel_timer.start()
        failures = []
        for task in tasks:
            try:
                self._signal(task)
            except OSError as error:
                failures.append(str(error))
        if failures:
            raise OSError('; '.join(failures))
        return True

    def skip_case(self, *, run_id, attempt_id, task_id, case_id):
        with self.changed:
            self._validate_attempt(run_id, attempt_id)
            if not identifier(task_id) or not isinstance(case_id, str) or not case_id:
                raise WorkspaceError('InvalidRequest', phase='control')
            for slot in self.slots:
                task = slot.task
                if (task and task.identity.task_id == task_id and task.case_id == case_id
                        and slot.generation == task.identity.generation):
                    break
            else:
                return False
            if self.record_control:
                self.record_control('skip', task.identity, case_id)
            self._settle_locked(slot, task, 'skip')
        self._finish_stops([(task, self._terminal(task, 'skipped', 'user_skipped',
                                                 '用户手动跳过该工况。'))])
        return True

    def stop_owned(self, reason='Calculation executor stopped', code='memory_stop'):
        terminals = []
        with self.changed:
            self.accepting = False
            for slot in self.slots:
                task = slot.task
                if task is not None:
                    self._settle_locked(slot, task, code)
                    terminals.append((task, self._terminal(task, 'cancelled', code, reason)))
                else:
                    self._retire_locked(slot, code)
            self.changed.notify_all()
        self._finish_stops(terminals)

    def shutdown(self, wait=True):
        with self.changed:
            first = not self.closed
            self.closed = True
            timer = self.cancel_timer
            if timer is not None:
                timer.cancel()
        if first:
            try:
                self.stop_owned('Calculation executor shut down', 'shutdown')
            finally:
                self._retire_queue.put(None)
        if wait and not getattr(self._notifications, 'active', False):
            if timer is not None and timer is not threading.current_thread():
                timer.join()
            self._retirement_owner.join()
            if self.cleanup_errors:
                raise RuntimeError(f'Controlled slot cleanup failed: {self.cleanup_errors}')

    def __enter__(self):
        return self

    def __exit__(self, exc_type, error, traceback):
        try:
            self.shutdown()
        except Exception as cleanup:
            if error is None:
                raise
            error.add_note(f'Secondary calculation cleanup failure: {cleanup}')
