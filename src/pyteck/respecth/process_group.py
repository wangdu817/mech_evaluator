"""Linux slot containment via a separate session/process group."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


class ProcessGroup:
    def __init__(self):
        self.process = None
        self.pid = None
        self.birth = None
        self.verified = False
        self.parent_in_job = None

    def launch(self, command, fds, env):
        self.process = subprocess.Popen(command, pass_fds=fds, start_new_session=True,
                                        stdin=subprocess.DEVNULL, env=env)
        self.pid = self.process.pid
        if os.getpgid(self.pid) != self.pid:
            raise OSError('Created worker failed process group verification')
        self.verified = True
        self.birth = int(self._stat(Path('/proc') / str(self.pid))[19])

    @staticmethod
    def _stat(path):
        return (path / 'stat').read_bytes().rsplit(b')', 1)[1].split()

    def members(self):
        if self.pid is None:
            return 0
        active = 0
        for path in Path('/proc').iterdir():
            if path.name.isdecimal():
                try:
                    stat = self._stat(path)
                    active += stat[0] != b'Z' and int(stat[2]) == self.pid
                except (ProcessLookupError, FileNotFoundError):
                    continue
        return active

    def terminate(self):
        if self.pid is not None:
            try:
                if self.verified:
                    os.killpg(self.pid, signal.SIGKILL)
                else:
                    os.kill(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def exitcode(self, milliseconds=0):
        if self.process is None:
            return None
        end = time.monotonic() + milliseconds / 1000
        while True:
            # Keep the group leader's PID reserved until final group cleanup.
            info = os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
            if info is not None:
                return info.si_status if info.si_code == os.CLD_EXITED else -info.si_status
            remaining = end - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(.01, remaining))

    def close(self):
        if self.process is not None:
            self.process.wait(timeout=0)
            self.process = None

    def owned_handles(self):
        return int(self.process is not None)


def watch_owner(descriptor):
    """A same-group sentinel makes loss of the L2 pipe kill the Linux group."""
    try:
        return subprocess.Popen(
            [sys.executable, '-B', '-c',
             'import os, signal, sys; fd = int(sys.argv[1]); '
             'os.read(fd, 1) or os.killpg(os.getpgrp(), signal.SIGKILL)',
             str(descriptor)],
            pass_fds=(descriptor,), stdin=subprocess.DEVNULL)
    finally:
        os.close(descriptor)
