"""Create a Windows slot directly inside its anonymous, non-breakaway Job."""
import ctypes as C
from ctypes import wintypes as W
import os
import subprocess

if os.name != 'nt':
    raise ImportError('Windows Job objects require Windows')

K = C.WinDLL('kernel32', use_last_error=True)
SIZE = C.c_size_t
PTR = C.c_void_p


class BasicLimits(C.Structure):
    _fields_ = [('process_time', C.c_int64), ('job_time', C.c_int64),
                ('flags', W.DWORD), ('min_working', SIZE), ('max_working', SIZE),
                ('active_limit', W.DWORD), ('affinity', SIZE),
                ('priority', W.DWORD), ('scheduling', W.DWORD)]


class ExtendedLimits(C.Structure):
    _fields_ = [('basic', BasicLimits), ('io', C.c_uint64 * 6),
                ('process_memory', SIZE), ('job_memory', SIZE),
                ('peak_process_memory', SIZE), ('peak_job_memory', SIZE)]


class Accounting(C.Structure):
    _fields_ = [('times', C.c_int64 * 4), ('faults', W.DWORD),
                ('total', W.DWORD), ('active', W.DWORD), ('terminated', W.DWORD)]


class StartupInfo(C.Structure):
    _fields_ = [('size', W.DWORD), ('reserved', W.LPWSTR), ('desktop', W.LPWSTR),
                ('title', W.LPWSTR), ('x', W.DWORD), ('y', W.DWORD),
                ('width', W.DWORD), ('height', W.DWORD), ('cols', W.DWORD),
                ('rows', W.DWORD), ('fill', W.DWORD), ('flags', W.DWORD),
                ('show', W.WORD), ('reserved_size', W.WORD), ('reserved_data', PTR),
                ('stdin', W.HANDLE), ('stdout', W.HANDLE), ('stderr', W.HANDLE)]


class StartupInfoEx(C.Structure):
    _fields_ = [('base', StartupInfo), ('attributes', PTR)]


class ProcessInfo(C.Structure):
    _fields_ = [('process', W.HANDLE), ('thread', W.HANDLE),
                ('pid', W.DWORD), ('tid', W.DWORD)]


def _api(name, result, *args):
    function = getattr(K, name)
    function.restype = result
    function.argtypes = args
    return function


_create_job = _api('CreateJobObjectW', W.HANDLE, PTR, W.LPCWSTR)
_set_job = _api('SetInformationJobObject', W.BOOL, W.HANDLE, C.c_int, PTR, W.DWORD)
_query_job = _api('QueryInformationJobObject', W.BOOL, W.HANDLE, C.c_int, PTR,
                  W.DWORD, C.POINTER(W.DWORD))
_in_job = _api('IsProcessInJob', W.BOOL, W.HANDLE, W.HANDLE, C.POINTER(W.BOOL))
_initialize = _api('InitializeProcThreadAttributeList', W.BOOL, PTR, W.DWORD,
                   W.DWORD, C.POINTER(SIZE))
_update = _api('UpdateProcThreadAttribute', W.BOOL, PTR, W.DWORD, SIZE, PTR, SIZE,
               PTR, PTR)
_delete = _api('DeleteProcThreadAttributeList', None, PTR)
_create_process = _api('CreateProcessW', W.BOOL, W.LPCWSTR, W.LPWSTR, PTR, PTR,
                       W.BOOL, W.DWORD, PTR, W.LPCWSTR, C.POINTER(StartupInfoEx),
                       C.POINTER(ProcessInfo))
_close = _api('CloseHandle', W.BOOL, W.HANDLE)
_terminate_job = _api('TerminateJobObject', W.BOOL, W.HANDLE, W.UINT)
_terminate_process = _api('TerminateProcess', W.BOOL, W.HANDLE, W.UINT)
_wait = _api('WaitForSingleObject', W.DWORD, W.HANDLE, W.DWORD)
_exit_code = _api('GetExitCodeProcess', W.BOOL, W.HANDLE, C.POINTER(W.DWORD))
_current = _api('GetCurrentProcess', W.HANDLE)
_times = _api('GetProcessTimes', W.BOOL, W.HANDLE, PTR, PTR, PTR, PTR)
_handle_info = _api('GetHandleInformation', W.BOOL, W.HANDLE, C.POINTER(W.DWORD))
_handle_count = _api('GetProcessHandleCount', W.BOOL, W.HANDLE, C.POINTER(W.DWORD))

PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x20002
PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x2000D
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
JOB_OBJECT_BASIC_PROCESS_ID_LIST = 3
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
CREATE_NO_WINDOW = 0x08000000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_MORE_DATA = 234
WAIT_TIMEOUT = 258


def _check(result, operation):
    if not result:
        error = C.WinError()
        error.strerror = f'{operation}: {error.strerror}'
        raise error
    return result


def in_job(process, job=None):
    value = W.BOOL()
    _check(_in_job(process, job, C.byref(value)), 'IsProcessInJob')
    return bool(value.value)


def current_handle_count():
    count = W.DWORD()
    _check(_handle_count(_current(), C.byref(count)), 'GetProcessHandleCount')
    return count.value


class WindowsJob:
    def __init__(self):
        self.job = None
        self.process = None
        self.thread = None
        self.pid = None
        self.birth = None
        self.parent_in_job = in_job(_current())
        self.verified = False
        self.inheritable = None

    def launch(self, command, handles, env):
        self.job = _check(_create_job(None, None), 'CreateJobObjectW')
        flags = W.DWORD()
        _check(_handle_info(self.job, C.byref(flags)), 'GetHandleInformation(Job)')
        self.inheritable = bool(flags.value & 1)
        if self.inheritable:
            raise OSError('Job handle must be noninheritable')
        limits = ExtendedLimits()
        limits.basic.flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _check(_set_job(self.job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                        C.byref(limits), C.sizeof(limits)), 'SetInformationJobObject')
        size = SIZE()
        _initialize(None, 2, 0, C.byref(size))
        if C.get_last_error() != ERROR_INSUFFICIENT_BUFFER:
            _check(False, 'InitializeProcThreadAttributeList size')
        attributes = C.create_string_buffer(size.value)
        _check(_initialize(attributes, 2, 0, C.byref(size)),
               'InitializeProcThreadAttributeList')
        try:
            jobs = (W.HANDLE * 1)(self.job)
            inherited = (W.HANDLE * len(handles))(*handles)
            for key, array in ((PROC_THREAD_ATTRIBUTE_JOB_LIST, jobs),
                               (PROC_THREAD_ATTRIBUTE_HANDLE_LIST, inherited)):
                _check(_update(attributes, 0, key, array, C.sizeof(array), None, None),
                       f'UpdateProcThreadAttribute(0x{key:x})')
            startup = StartupInfoEx()
            startup.base.size = C.sizeof(startup)
            startup.attributes = C.cast(attributes, PTR)
            argv = C.create_unicode_buffer(subprocess.list2cmdline(command))
            environment = C.create_unicode_buffer(
                '\0'.join(f'{k}={v}' for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + '\0')
            info = ProcessInfo()
            _check(_create_process(command[0], argv, None, None, True,
                       EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW,
                       environment, None, C.byref(startup), C.byref(info)),
                   'CreateProcessW with PROC_THREAD_ATTRIBUTE_JOB_LIST')
            self.process, self.thread, self.pid = info.process, info.thread, info.pid
        finally:
            _delete(attributes)
        timestamps = (C.c_uint64 * 4)()
        stamps = [C.byref(timestamps, offset * 8) for offset in range(4)]
        _check(_times(self.process, *stamps), 'GetProcessTimes')
        self.birth = timestamps[0]
        if not in_job(self.process, self.job):
            raise OSError(5, 'Created worker failed Job membership verification')
        self.verified = True
        _check(_close(self.thread), 'CloseHandle(primary thread)')
        self.thread = None

    def members(self):
        if self.job is None:
            return 0
        value = Accounting()
        _check(_query_job(self.job, JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
                          C.byref(value), C.sizeof(value), None), 'QueryInformationJobObject')
        return value.active

    def member_pids(self):
        if self.job is None:
            return []
        capacity = max(4, self.members())
        while True:
            class PidList(C.Structure):
                _fields_ = [('assigned', W.DWORD), ('listed', W.DWORD),
                            ('pids', SIZE * capacity)]
            value = PidList()
            if _query_job(self.job, JOB_OBJECT_BASIC_PROCESS_ID_LIST,
                          C.byref(value), C.sizeof(value), None):
                return list(value.pids[:value.listed])
            if C.get_last_error() != ERROR_MORE_DATA:
                _check(False, 'QueryInformationJobObject(ProcessIdList)')
            capacity = max(value.assigned, capacity * 2)

    def terminate(self):
        # The exact process handle is a fallback only when membership failed
        # and the Job list also lacks that PID. Do not race a Job kill by
        # separately terminating the same already-exiting member.
        outside = (self.process is not None and not self.verified
                   and self.pid not in self.member_pids())
        if self.job is not None:
            _check(_terminate_job(self.job, 1), 'TerminateJobObject')
        if outside and self.exitcode() is None and not _terminate_process(self.process, 1):
            code = C.get_last_error()
            if self.exitcode(100) is None:
                error = C.WinError(code)
                error.strerror = f'TerminateProcess after Job verification failure: {error.strerror}'
                raise error

    def exitcode(self, milliseconds=0):
        if self.process is None:
            return None
        status = _wait(self.process, milliseconds)
        if status == WAIT_TIMEOUT:
            return None
        _check(status == 0, 'WaitForSingleObject')
        value = W.DWORD()
        _check(_exit_code(self.process, C.byref(value)), 'GetExitCodeProcess')
        return value.value

    def close(self):
        failures = []
        for name in ('thread', 'process', 'job'):
            handle = getattr(self, name)
            if handle is not None:
                try:
                    _check(_close(handle), f'CloseHandle({name})')
                except OSError as error:
                    failures.append(str(error))
                else:
                    setattr(self, name, None)
        if failures:
            raise OSError('; '.join(failures))

    def owned_handles(self):
        return sum(handle is not None for handle in (self.job, self.process, self.thread))
