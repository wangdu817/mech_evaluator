"""Bounded execution policies; no changes to chemistry or solver tolerances."""
from concurrent.futures import TimeoutError
import ctypes
import os
import time
import psutil

GIB = 1024**3


def memory_snapshot():
    physical = psutil.virtual_memory()
    snapshot = {'available':physical.available, 'total':physical.total, 'commit_available':None}
    if os.name == 'nt':
        class Status(ctypes.Structure):
            _fields_ = [('length',ctypes.c_ulong),('load',ctypes.c_ulong)]+[(name,ctypes.c_ulonglong) for name in
                ('total_phys','avail_phys','total_page','avail_page','total_virtual','avail_virtual','avail_extended')]
        status=Status(); status.length=ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            snapshot['commit_available']=status.avail_page
    return snapshot


def pressure_reason(snapshot=None):
    snapshot=memory_snapshot() if snapshot is None else snapshot
    reserve=GIB
    if snapshot['available']<reserve:
        return f"Memory guard: physical available {snapshot['available']/GIB:.2f} GiB below reserve {reserve/GIB:.2f} GiB"
    if snapshot.get('commit_available') is not None and snapshot['commit_available']<reserve:
        return f"Memory guard: Windows commit available {snapshot['commit_available']/GIB:.2f} GiB below reserve {reserve/GIB:.2f} GiB"
    return ''



def process_pressure_reason():
    """Protect system headroom without imposing a computation size limit."""
    return pressure_reason()


def pool_pressure(pool, worker_limit=None):
    """Protect system headroom; workers have no default memory size limit."""
    reason=pressure_reason()
    if reason: return reason
    if worker_limit is None: return ''
    return pool_recycle_reason(pool, worker_limit).replace('Worker recycle:', 'Memory guard:')


def pool_recycle_reason(pool, soft_limit=None):
    """Drain healthy workers after their current tasks instead of killing them."""
    if soft_limit is None:
        return ''
    # Python 3.13 has no public terminate_workers; inspect only our owned pool.
    owned = getattr(pool, 'owned_processes', None)
    for process in (owned if owned is not None else (getattr(pool, '_processes', None) or {})).values():
        try:
            info=psutil.Process(process.pid).memory_info()
            private=getattr(info,'private',info.rss)
            if max(info.rss,private)>soft_limit:
                return (f'Worker recycle: owned worker {process.pid} reached '
                        f'RSS {info.rss/GIB:.2f} GiB / private {private/GIB:.2f} GiB '
                        f'(soft threshold {soft_limit/GIB:g} GiB)')
        except (psutil.NoSuchProcess,psutil.AccessDenied): pass
    return ''


def stop_owned_pool(pool):
    """Emergency stop is restricted to workers owned by this executor."""
    stop = getattr(pool, 'stop_owned', None)
    if stop is not None:
        stop()
        pool._cleanup_retired()
        return
    processes=list((getattr(pool,'_processes',None) or {}).values())
    # Native Chemkin tasks live below our Python workers. Collect descendants
    # before terminating parents, otherwise they become orphaned license holders.
    descendants = []
    for process in processes:
        try:
            descendants.extend(psutil.Process(process.pid).children(recursive=True))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    for process in reversed(descendants):
        try:
            process.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    _, alive = psutil.wait_procs(descendants, timeout=1)
    for process in alive:
        try:
            process.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    for process in processes:
        if process.is_alive(): process.terminate()
    for process in processes:
        process.join(timeout=1)
        if process.is_alive(): process.kill()


def monitored_result(pool, future, cancel_file=None):
    from .solvers import Cancelled
    while True:
        reason=pool_pressure(pool)
        if cancel_file and os.path.exists(cancel_file): reason='Analysis cancellation requested'
        if reason:
            stop_owned_pool(pool)
            raise Cancelled(reason)
        try: return future.result(timeout=.25)
        except TimeoutError: pass
