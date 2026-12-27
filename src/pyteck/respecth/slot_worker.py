"""Private pipe protocol and process lifetime for one warm calculation slot."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict
import os
from pathlib import Path
from tempfile import mkdtemp
import pickle
from queue import Queue
import sys
import threading
import time


def _write(stream, item):
    pickle.dump(item, stream, protocol=pickle.HIGHEST_PROTOCOL)
    stream.flush()


def _inherited_fd(value, flags):
    if os.name == 'nt':
        import msvcrt
        value = msvcrt.open_osfhandle(value, flags | os.O_BINARY)
    os.set_inheritable(value, False)
    return value


def main():
    request = _inherited_fd(int(sys.argv[1]), os.O_RDONLY)
    response = _inherited_fd(int(sys.argv[2]), os.O_WRONLY)
    if os.environ.get('PYTECK_SLOT_CWD'):
        os.chdir(os.environ.pop('PYTECK_SLOT_CWD'))
    if len(sys.argv) == 4:
        from .process_group import watch_owner
        watch_owner(_inherited_fd(int(sys.argv[3]), os.O_RDONLY))
    with os.fdopen(request, 'rb') as source, os.fdopen(response, 'wb') as sink:
        _write(sink, ('ready', os.getpid()))
        while True:
            item = pickle.load(source)
            if item is None:
                return
            identity, command, case, args = item
            _write(sink, ('received', identity))
            _write(sink, ('started', identity))
            try:
                result = command(case, *args)
            except Exception as error:
                _write(sink, ('error', identity, type(error).__name__, str(error)))
            else:
                _write(sink, ('result', identity, result))


class WorkerLost(RuntimeError):
    def __init__(self, reason, *, exitcode=None, before_delivery=False):
        super().__init__(str(reason))
        self.exitcode = exitcode
        self.before_delivery = before_delivery


# Windows temporarily marks only the two child pipe ends inheritable. Prevent
# simultaneous slot launches from overlapping that inheritance window.
_launch_lock = threading.Lock()
_scratch_scope = ContextVar('slot_scratch_scope', default=None)


@contextmanager
def slot_scratch_scope(directory):
    # Limit the factory default to slots created by the current run owner.
    token = _scratch_scope.set(directory)
    try:
        yield
    finally:
        _scratch_scope.reset(token)


class SlotWorker:
    def __init__(self, *, scratch=None):
        if os.name == 'nt':
            from .windows_job import WindowsJob
            self.group = WindowsJob()
        elif sys.platform == 'linux':
            from .process_group import ProcessGroup
            self.group = ProcessGroup()
        else:
            raise OSError(f'No controlled calculation slots on {sys.platform}')
        self.scratch = scratch if scratch is not None else _scratch_scope.get()
        self.directory = None
        self.worker_pid = None
        self.requests = Queue()
        self.stopping = threading.Event()
        self.launch_done = threading.Event()
        self._pipe_fds = set()
        self._pipe_close_error = None
        self.thread = threading.Thread(target=self._serve, name='calculation-slot', daemon=True)
        self.thread.start()

    def send(self, identity, function, case, args, event, complete):
        self.requests.put((identity, function, case, args, event, complete))

    def _close_fds(self, fds):
        first_error = None
        for fd in fds:
            try:
                os.close(fd)
            except OSError as error:
                if first_error is None:
                    first_error = error
            else:
                self._pipe_fds.remove(fd)
        if first_error is not None:
            raise first_error

    def _open(self):
        owned = self._pipe_fds
        request, send = os.pipe()
        owned.update((request, send))
        receive, response = os.pipe()
        owned.update((receive, response))
        child = (request, response)
        watchdog = None
        if sys.platform == 'linux':
            guard, watchdog = os.pipe()
            owned.update((guard, watchdog))
            child += (guard,)
        env = os.environ.copy()
        env.pop('PYTECK_SLOT_CWD', None)
        if self.scratch is not None:
            self.directory = Path(mkdtemp(prefix='s-', dir=self.scratch))
            for key in ('PYTECK_SLOT_CWD', 'TEMP', 'TMP', 'TMPDIR'):
                env[key] = str(self.directory)
        env['PYTHONPATH'] = os.pathsep.join(os.path.abspath(path) for path in sys.path)
        for key in ('OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'OMP_NUM_THREADS', 'BLIS_NUM_THREADS'):
            env[key] = '1'
        with _launch_lock:
            if self.stopping.is_set():
                raise RuntimeError('Slot stopped before launch')
            if os.name == 'nt':
                import msvcrt
                for fd in child:
                    os.set_inheritable(fd, True)
                values = tuple(msvcrt.get_osfhandle(fd) for fd in child)
            else:
                values = child
            command = [sys.executable, '-B', '-m', 'pyteck.respecth.slot_worker',
                       *map(str, values)]
            try:
                self.group.launch(command, values, env)
            finally:
                self._close_fds(child)
        return send, receive, watchdog

    def _serve(self):
        complete = None
        delivering = False
        try:
            # Launch is lazy so intent can be recorded before first delivery.
            request = self.requests.get()
            if request is None:
                return
            complete = request[-1]
            send, receive, watchdog = self._open()
            self.launch_done.set()
            with os.fdopen(send, 'wb', closefd=False) as sink:
                with os.fdopen(receive, 'rb', closefd=False) as source:
                    kind, self.worker_pid = pickle.load(source)
                    if kind != 'ready':
                        raise ValueError('Expected slot readiness')
                    while request is not None and not self.stopping.is_set():
                        identity, function, case, args, event, complete = request
                        generation = asdict(identity)
                        delivering = True
                        _write(sink, (generation, function, case, args))
                        while True:
                            kind, returned_identity, *payload = pickle.load(source)
                            if returned_identity != generation:
                                raise ValueError('Foreign slot generation in worker reply')
                            if kind in ('received', 'started'):
                                if event:
                                    event(kind)
                            elif kind == 'result':
                                complete(payload[0], None)
                                break
                            elif kind == 'error':
                                name, detail = payload
                                complete(None, RuntimeError(f'{name}: {detail}'))
                                break
                            else:
                                raise ValueError('Unknown slot response')
                        complete = None
                        delivering = False
                        request = self.requests.get()
                    if not delivering:
                        _write(sink, None)
                        if watchdog is not None:
                            os.write(watchdog, b'1')
        except Exception as error:
            self.launch_done.set()
            if complete and not self.stopping.is_set():
                code = self.group.exitcode(250)
                complete(None, WorkerLost(error, exitcode=code, before_delivery=not delivering))
        finally:
            self.launch_done.set()
            try:
                self._close_fds(tuple(self._pipe_fds))
            except OSError as error:
                self._pipe_close_error = str(error)

    def retire(self, evidence):
        self.stopping.set()
        self.requests.put(None)
        deadline = time.monotonic() + 5
        if not self.launch_done.wait(timeout=max(0, deadline - time.monotonic())):
            raise RuntimeError('Slot creation did not return within the cleanup budget')
        group = self.group
        evidence.update(pid=group.pid, worker_pid=self.worker_pid, birth=group.birth,
                        parent_in_job=group.parent_in_job, verified=group.verified,
                        handles_before=group.owned_handles())
        try:
            evidence['members_before'] = group.members()
            if hasattr(group, 'member_pids'):
                evidence['member_pids_before'] = group.member_pids()
                evidence['job_handle_inheritable'] = group.inheritable
            # Wait for the OS process tree, since the pipe thread can exit first.
            cause = evidence['cause']
            grace = .15
            if cause in ('shutdown', 'recycle', 'memory_recycle'):
                grace = .5
            elif cause == 'cancel_timeout':
                grace = 0
            grace_end = time.monotonic() + grace
            while group.members() and time.monotonic() < grace_end:
                time.sleep(.01)
            forced_at = None
            if group.members() or (
                    not group.verified and group.process is not None and group.exitcode() is None):
                evidence['forced'] = True
                forced_at = time.monotonic()
                group.terminate()
            while True:
                members = group.members()
                exited = group.process is None or group.exitcode() is not None
                evidence['members_after'] = members
                if not members and exited:
                    if forced_at is not None:
                        evidence['force_to_zero_seconds'] = time.monotonic() - forced_at
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(f'Slot did not drain: {members} live controlled members')
                time.sleep(.01)
            self.thread.join(timeout=max(0, deadline - time.monotonic()))
            evidence['pipe_thread_alive'] = self.thread.is_alive()
            if evidence['pipe_thread_alive']:
                raise RuntimeError('Slot pipe thread or channel did not close')
            evidence['pipe_fds_after'] = len(self._pipe_fds)
            if evidence['pipe_fds_after']:
                raise RuntimeError(f'Slot retained pipe descriptors: {self._pipe_close_error}')
        except Exception:
            try:
                group.close()
            except Exception as close_error:
                evidence['close_error'] = str(close_error)
            evidence['handles_after'] = group.owned_handles()
            raise
        try:
            group.close()
        finally:
            evidence['handles_after'] = group.owned_handles()
        if evidence['handles_after']:
            raise RuntimeError('Slot retained process or Job handles')
        if self.directory is not None:
            from shutil import rmtree
            evidence['scratch_id'] = self.directory.name
            while True:
                try:
                    rmtree(self.directory)
                    break
                except OSError as error:
                    # Windows can retain a short-lived working-directory share after Job drain.
                    if getattr(error, 'winerror', None) not in (5, 32, 33) or time.monotonic() >= deadline:
                        raise
                    time.sleep(.05)
            evidence['scratch_cleaned'] = True


if __name__ == '__main__':
    try:
        main()
    except EOFError:
        pass
