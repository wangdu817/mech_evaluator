import multiprocessing
import os
from pathlib import Path
import time

import pytest

from pyteck.respecth.models import CaseResult, RunConfig
from pyteck.respecth.task_executor import TaskExecutor


def _probe(case):
    if case.get('crash'):
        os._exit(7)
    if case.get('delay'):
        time.sleep(case['delay'])
    if case.get('block'):
        Path(case['ready']).write_text(str(os.getpid()))
        time.sleep(60)
    return CaseResult(case['id'], 'success', metadata={'pid': os.getpid()})


def test_timeout_replaces_only_expired_worker_and_continues(tmp_path):
    now = [0.0]
    ready = tmp_path / 'ready'
    with TaskExecutor(2, multiprocessing.get_context('spawn'),
                      clock=lambda: now[0]) as pool:
        slow = pool.submit(_probe, {'id': 'slow', 'block': True, 'ready': str(ready)})
        healthy = pool.submit(_probe, {'id': 'healthy'})
        healthy_pid = healthy.result(timeout=30).metadata['pid']
        deadline = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert ready.exists()
        expired_pid = int(ready.read_text())
        now[0] = 7199
        pool.expire_tasks()
        assert not slow.done()
        now[0] = 7201
        pool.expire_tasks()
        result = slow.result(timeout=5)
        assert result.status == 'solver_failed'
        assert result.metadata['reason_code'] == 'task_timeout'
        assert result.metadata['task_timeout_seconds'] == 7200
        assert '已跳过' in result.reason
        assert expired_pid not in pool._processes
        assert healthy_pid in pool._processes
        # Both the replacement slot and the untouched slot remain usable.
        replacement = pool.submit(_probe, {'id': 'next', 'delay': .2})
        untouched = pool.submit(_probe, {'id': 'next_healthy'})
        assert replacement.result(timeout=30).metadata['pid'] != expired_pid
        assert untouched.result(timeout=30).metadata['pid'] == healthy_pid


def _config(tmp_path, **options):
    return RunConfig.from_dict(dict(datasets=['input.xml'], output=str(tmp_path),
        mechanisms=[{'id': 'test', 'path': 'mechanism.yaml'}], **options))


def test_native_crash_is_recorded_and_other_workers_continue():
    with TaskExecutor(2, multiprocessing.get_context('spawn')) as pool:
        crashed = pool.submit(_probe, {'id': 'crash', 'crash': True})
        healthy = pool.submit(_probe, {'id': 'healthy', 'delay': .5})
        result = crashed.result(timeout=30)
        assert result.status == 'solver_failed'
        assert result.metadata['reason_code'] == 'worker_crash'
        assert 7 in result.metadata['worker_exitcodes']
        assert '0x00000007' in result.reason
        pool.expire_tasks()
        replacement = pool.submit(_probe, {'id': 'replacement'})
        assert replacement.result(timeout=30).status == 'success'
        assert healthy.result(timeout=30).status == 'success'


def test_default_and_configured_timeout(tmp_path):
    assert _config(tmp_path).task_timeout_seconds == 7200
    assert _config(tmp_path, task_timeout_seconds=60).to_dict()['task_timeout_seconds'] == 60


@pytest.mark.parametrize('value', [0, -1, True, float('inf'), float('nan'), '7200'])
def test_invalid_timeout_rejected(tmp_path, value):
    with pytest.raises(ValueError, match='task_timeout_seconds'):
        _config(tmp_path, task_timeout_seconds=value)
