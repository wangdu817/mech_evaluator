import multiprocessing
import os
from pathlib import Path

import pytest

from pyteck.respecth.models import CaseResult
from pyteck.respecth.task_executor import TaskExecutor
from pyteck.respecth.workspace_protocol import WorkspaceError


def probe(case):
    return CaseResult(case['id'], 'success', metadata={'pid': os.getpid()})


def test_completed_count_recycles_before_ninth_and_seventeenth():
    with TaskExecutor(1, multiprocessing.get_context('spawn')) as pool:
        generations = []
        for index in range(17):
            future = pool.submit(probe, {'id': f'case-{index}'})
            future.result(timeout=15)
            generations.append(future.identity.generation)
        assert generations == [1] * 8 + [2] * 8 + [3]
        assert pool.recycles == 2
    assert [item['generation'] for item in pool.retirement_evidence] == [1, 2, 3]
    assert len({item['birth'] for item in pool.retirement_evidence}) == 3
    for item in pool.retirement_evidence:
        assert_drained(item)
    _record('heat-recycle', pool.retirement_evidence)


def test_stale_attempt_cannot_cancel_current_generation():
    with TaskExecutor(1, multiprocessing.get_context('spawn'),
                      run_id='run', attempt_id='current') as pool:
        with pytest.raises(WorkspaceError, match='409 AttemptStale'):
            pool.cancel(run_id='run', attempt_id='old')
        assert pool.submit(probe, {'id': 'case'}).result(timeout=15).status == 'success'


def test_dispatch_without_receipt_stays_indeterminate(tmp_path):
    from pyteck.respecth.recovery import DispatchJournal, unresolved_cases
    from pyteck.respecth.task_executor import TaskIdentity

    identity = TaskIdentity(0, 1, 'run', 'attempt', 'task')
    journal = DispatchJournal(tmp_path)
    journal.intent(identity, 'case')
    assert unresolved_cases(tmp_path)['case'].metadata['reason_code'] == 'indeterminate'
    assert not list(Path(tmp_path).rglob('receipt.json'))


def staged_success(case, output, predictions):
    import json
    import h5py

    history = Path(output) / 'cache' / (case['id'] + '.h5')
    history.parent.mkdir(exist_ok=True)
    validation = {'passed': True, 'method': 'solver_completion'}
    with h5py.File(history, 'w') as store:
        store.attrs.update(case_id=case['id'], complete=True, validation=json.dumps(validation))
        store.create_dataset('temperature', data=[900.0])
        store.create_dataset('mole_fractions', data=[[1.0]])
    return CaseResult(case['id'], 'success', predictions,
                      history_path=str(history), validation=validation)


class InlineSlot:
    """Scheduler-only test double for locally defined probe functions."""
    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        self.executor = ThreadPoolExecutor(1)
        self.worker_pid = None
        self.group = SimpleNamespace(pid=None)

    def send(self, identity, function, case, args, event, complete):
        from concurrent.futures.process import BrokenProcessPool
        from pyteck.respecth.slot_worker import WorkerLost

        def work():
            if event:
                event('received')
                event('started')
            try:
                result = function(case, *args)
            except BrokenProcessPool as error:
                complete(None, WorkerLost(error))
            except Exception as error:
                complete(None, error)
            else:
                complete(result, None)

        self.executor.submit(work)

    def retire(self, evidence):
        self.executor.shutdown()
        evidence.update(members_before=0, members_after=0, handles_before=0, handles_after=0)


def _record(name, evidence):
    import json
    target = os.environ.get('T05B_JOB_EVIDENCE')
    if target:
        (Path(target) / (name + '.json')).write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')


def _wait_for(path):
    import time
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            contents = path.read_text(encoding='utf-8')
            if contents:
                return contents
        except (FileNotFoundError, PermissionError):
            pass
        time.sleep(.02)
    raise AssertionError(f'Worker did not create {path}')


def hold_tree(case):
    import json
    import subprocess
    import sys
    import time
    import psutil

    child = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(60)'])
    identities = [{'pid': pid, 'born': psutil.Process(pid).create_time()}
                  for pid in (os.getpid(), child.pid)]
    target = Path(case['ready'])
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(identities), encoding='utf-8')
    temporary.replace(target)
    time.sleep(60)


def hold_cooperatively(case, marker):
    import time

    Path(case['ready']).write_text(str(os.getpid()), encoding='utf-8')
    while not Path(marker).is_file():
        time.sleep(.02)
    return CaseResult(case['id'], 'cancelled')


def nested_probe(case):
    with TaskExecutor(1) as pool:
        result = pool.submit(probe, case).result(timeout=20)
        assert result.status == 'success'
    return pool.retirement_evidence


def assert_drained(evidence):
    assert evidence['verified']
    assert evidence['members_before'] >= 1
    assert evidence['members_after'] == evidence['handles_after'] == 0
    assert evidence['birth']
    assert evidence['pipe_fds_after'] == 0
    assert not evidence['pipe_thread_alive']
    assert evidence['seconds'] < 5


def _nested_round():
    with TaskExecutor(1) as outer:
        nested = outer.submit(nested_probe, {'id': 'nested'}).result(timeout=30)
        assert nested[0]['parent_in_job']
        assert_drained(nested[0])
    assert_drained(outer.retirement_evidence[0])
    return outer, {'outer': outer.retirement_evidence, 'nested': nested}


def _handle_rounds(scenario, root):
    """Isolate the process-wide counter from unrelated pytest activity."""
    import json
    from pyteck.respecth.windows_job import current_handle_count

    root = Path(root)
    executors = []
    counts = []
    rounds = []
    for index in range(5):
        attempt = root / str(index)
        attempt.mkdir()
        before = current_handle_count()
        if scenario == 'nested':
            executor, evidence = _nested_round()
        else:
            executor, evidence = _force_drain_round(attempt, scenario)
        # Keep closed objects retained, so destructor cleanup cannot mask a leak.
        assert not executor._retirement_owner.is_alive()
        assert executor.cancel_timer is None or not executor.cancel_timer.is_alive()
        executors.append(executor)
        after = current_handle_count()
        counts.append({'warmup': index < 2, 'before': before, 'after': after, 'delta': after - before})
        rounds.append(evidence)
    assert counts[2]['before'] == counts[1]['after'], counts
    plateau = counts[2]['before']
    assert all(item['before'] == item['after'] == plateau for item in counts[2:]), counts
    result = {**rounds[-1], 'parent_handles_before': plateau,
              'parent_handles_after': counts[-1]['after'],
              'handle_rounds': counts, 'round_evidence': rounds}
    (root / 'sample.json').write_text(json.dumps(result, indent=2), encoding='utf-8')


def _isolated_handle_rounds(scenario, root):
    import json
    import subprocess
    import sys

    command = [sys.executable, '-B', '-c',
               'import sys; from tests.test_t05b_controlled import _handle_rounds; '
               '_handle_rounds(sys.argv[1], sys.argv[2])', scenario, str(root)]
    process = subprocess.run(command, capture_output=True, text=True, encoding='utf-8', timeout=200)
    assert process.returncode == 0, process.stdout + process.stderr
    return json.loads((root / 'sample.json').read_text(encoding='utf-8'))


@pytest.mark.skipif(os.name != 'nt', reason='Windows Job accounting')
def test_nested_job_and_handle_counts(tmp_path):
    _record('nested', _isolated_handle_rounds('nested', tmp_path))


@pytest.mark.skipif(os.name != 'nt', reason='Windows Job binding')
def test_binding_rejection_delivers_no_request(monkeypatch, tmp_path):
    from pyteck.respecth import windows_job

    actual = windows_job.in_job
    monkeypatch.setattr(windows_job, 'in_job',
                        lambda process, job=None: actual(process) if job is None else False)
    ready = tmp_path / 'ready'
    with TaskExecutor(1) as pool:
        value = pool.submit(hold_tree, {'id': 'blocked', 'ready': str(ready)}).result(timeout=15)
        assert value.metadata['reason_code'] == 'binding_or_startup_failure'
        assert not ready.exists()
    evidence = pool.retirement_evidence[0]
    assert not evidence['verified'] and evidence['members_after'] == evidence['handles_after'] == 0
    _record('binding-rejected', {'result': value.reason, 'retirement': evidence})


def test_quarantines_slot_if_handle_remains(monkeypatch):
    close = None
    try:
        with pytest.raises(RuntimeError, match='cleanup failed'):
            with TaskExecutor(1) as pool:
                pool.submit(probe, {'id': 'first'}).result(timeout=15)
                slot = pool.slots[0]
                group = slot.worker.group
                close = group.close
                monkeypatch.setattr(group, 'close', lambda: None)
                with pool.changed:
                    pool._retire_locked(slot, 'recycle')
                pool._cleanup_retired()
                assert slot.quarantined and pool.retired == []
                assert pool.retirement_evidence[0]['handles_after'] > 0
                with pytest.raises(RuntimeError, match='isolated'):
                    pool.submit(probe, {'id': 'second'})
                assert slot.generation == 1
    finally:
        if close:
            close()
    _record('handle-leak-fault', pool.retirement_evidence)


def test_late_callback_cannot_overwrite_new_generation():
    import threading

    callbacks = []
    ready = threading.Event()

    class ControlledSlot(InlineSlot):
        def send(self, identity, function, case, args, event, complete):
            callbacks.append(complete)
            ready.set()

    with TaskExecutor(1, worker_factory=ControlledSlot) as pool:
        first = pool.submit(probe, {'id': 'first'})
        assert ready.wait(1)
        assert pool.skip_case(run_id=pool.run_id, attempt_id=pool.attempt_id,
                              task_id=first.identity.task_id, case_id='first')
        ready.clear()
        second = pool.submit(probe, {'id': 'second'})
        assert ready.wait(1)
        assert second.identity.generation == first.identity.generation + 1
        callbacks[0](CaseResult('first', 'success'), None)
        assert not second.done()
        assert first.result().status == 'skipped'
        callbacks[1](CaseResult('second', 'success'), None)
        assert second.result().case_id == 'second'
    _record('late-callback', pool.retirement_evidence)


def _assert_exited(item, deadline):
    import time
    import psutil

    try:
        process = psutil.Process(item['pid'])
        if process.create_time() == item['born']:
            process.wait(timeout=max(0, deadline - time.monotonic()))
    except psutil.NoSuchProcess:
        pass


def _force_drain_round(tmp_path, reason):
    import json
    import time
    import psutil
    from pyteck.respecth.memory_control import stop_owned_pool

    now = [0.0]
    slow_ready = tmp_path / 'target.json'
    peer_ready = tmp_path / 'peer.json'
    with TaskExecutor(2, clock=lambda: now[0], timeout_seconds=60) as pool:
        slow = pool.submit(hold_tree, {'id': 'target', 'ready': str(slow_ready)})
        peer = pool.submit(hold_tree, {'id': 'peer', 'ready': str(peer_ready)})
        target_tree = json.loads(_wait_for(slow_ready))
        peer_tree = json.loads(_wait_for(peer_ready))
        started = time.monotonic()
        if reason == 'skip':
            assert pool.skip_case(run_id=pool.run_id, attempt_id=pool.attempt_id,
                                  task_id=slow.identity.task_id, case_id='target')
        elif reason == 'timeout':
            now[0] = 61
            # Give only the first task the expired deadline.
            with pool.changed:
                pool.slots[peer.identity.slot_id].task.started = 50
            pool.expire_tasks()
        elif reason == 'memory':
            stop_owned_pool(pool)
        else:
            assert pool.cancel(run_id=pool.run_id, attempt_id=pool.attempt_id)
            with pytest.raises(RuntimeError, match='closed to submissions'):
                pool.submit(probe, {'id': 'forbidden'})
            now[0] = 29.9
            pool.expire_tasks()
            assert not slow.done()
            now[0] = 30
            pool.expire_tasks()
        pool._cleanup_retired()
        elapsed = time.monotonic() - started
        expected = {'skip': 'user_skipped', 'timeout': 'task_timeout',
                    'memory': 'memory_stop', 'cancel': 'user_cancelled'}[reason]
        assert slow.result().metadata['reason_code'] == expected
        assert elapsed < 5
        initial_retirements = list(pool.retirement_evidence)
        for evidence in initial_retirements:
            assert_drained(evidence)
            assert evidence['forced']
            assert evidence['members_before'] >= 2
            assert evidence['force_to_zero_seconds'] < 5
        for item in target_tree:
            _assert_exited(item, started + 5)
        if reason in ('skip', 'timeout'):
            assert not peer.done()
            evidence = initial_retirements[0]
            assert all(item['pid'] in evidence.get('member_pids_before', [x['pid'] for x in target_tree])
                       for item in target_tree)
            for item in peer_tree:
                process = psutil.Process(item['pid'])
                assert process.create_time() == item['born']
                assert item['pid'] not in evidence.get('member_pids_before', [])
        else:
            for item in peer_tree:
                _assert_exited(item, started + 5)
    for evidence in pool.retirement_evidence:
        assert_drained(evidence)
    return pool, {'target': target_tree, 'neighbor': peer_tree,
                  'neighbor_survived': reason in ('skip', 'timeout'),
                  'elapsed_seconds': elapsed, 'initial_retirements': initial_retirements,
                  'all_retirements': pool.retirement_evidence}


@pytest.mark.parametrize('reason', ['skip', 'timeout', 'memory', 'cancel'])
def test_force_drain_owns_descendants_and_preserves_neighbor(tmp_path, reason):
    if os.name == 'nt':
        evidence = _isolated_handle_rounds(reason, tmp_path)
    else:
        _, evidence = _force_drain_round(tmp_path, reason)
    _record(reason, evidence)


def test_cooperative_cancel_uses_only_private_marker(tmp_path):
    marker = tmp_path / 'CANCEL'
    ready = tmp_path / 'ready'
    with TaskExecutor(1) as pool:
        active = pool.submit(hold_cooperatively, {'id': 'active', 'ready': str(ready)},
                             prepare=lambda _: ((str(marker),), marker, None))
        _wait_for(ready)
        assert pool.cancel(run_id=pool.run_id, attempt_id=pool.attempt_id)
        assert active.result(timeout=10).status == 'cancelled'
        assert not pool.retirement_evidence  # The worker answered cooperatively before shutdown.
        assert not pool.cancel(run_id=pool.run_id, attempt_id=pool.attempt_id)
    assert marker.exists()
    assert_drained(pool.retirement_evidence[0])
    _record('cooperative', {'cooperative_result': 'cancelled',
                            'shutdown': pool.retirement_evidence[0]})


def test_missing_batch_receipt_with_published_case_stays_indeterminate(tmp_path, monkeypatch):
    from pyteck.respecth import recovery
    from pyteck.respecth.task_executor import TaskIdentity

    journal = recovery.DispatchJournal(tmp_path)
    identity = TaskIdentity(0, 1, 'run', 'attempt', 'job')
    work = journal.intent(identity, 'case')
    journal.event(identity, 'received')
    journal.event(identity, 'started')
    result = staged_success({'id': 'case'}, work, {'signal': 1.0})
    original = recovery.atomic_json

    def fail_receipt(path, value):
        if path.name == 'receipt.json':
            assert (tmp_path / 'cache' / 'history' / 'job.h5').is_file()
            assert (journal.task(identity) / 'case.json').is_file()
            assert not (tmp_path / 'cache' / 'case.json').exists()
            raise OSError('fail immediately before batch receipt')
        return original(path, value)

    monkeypatch.setattr(recovery, 'atomic_json', fail_receipt)
    with pytest.raises(OSError, match='immediately before batch receipt'):
        journal.commit(identity, result)
    manifest = {'run_id': 'run', 'attempt_id': 'attempt',
                'execution': {'dispatch_protocol': 1}, 'cases': [{'id': 'case'}], 'results': []}
    assert recovery.reconcile_results(tmp_path, manifest)['case']['status'] == 'indeterminate'
    assert recovery.unresolved_cases(tmp_path)['case'].status == 'indeterminate'


def test_batch_receipt_survives_interrupted_cache_projection(tmp_path, monkeypatch):
    from pyteck.respecth import recovery
    from pyteck.respecth.task_executor import TaskIdentity

    journal = recovery.DispatchJournal(tmp_path)
    identity = TaskIdentity(0, 1, 'run', 'attempt', 'job')
    work = journal.intent(identity, 'case')
    journal.event(identity, 'received')
    journal.event(identity, 'started')
    result = staged_success({'id': 'case'}, work, {'signal': 1.0})
    original = recovery.atomic_json

    def fail_projection(path, value):
        if path == tmp_path / 'cache' / 'case.json':
            assert (journal.task(identity) / 'receipt.json').is_file()
            raise OSError('fail after batch receipt')
        return original(path, value)

    monkeypatch.setattr(recovery, 'atomic_json', fail_projection)
    with pytest.raises(OSError, match='after batch receipt'):
        journal.commit(identity, result)
    assert not (tmp_path / 'cache' / 'case.json').exists()
    committed = recovery.latest_dispatch_results(tmp_path)['case']
    assert committed.status == 'success'
    assert Path(committed.history_path).name == 'job.h5'


def owner_probe(directory):
    import json
    import time
    import psutil

    directory = Path(directory)
    with TaskExecutor(1) as pool:
        pool.submit(hold_tree, {'id': 'child', 'ready': str(directory / 'children.json')})
        _wait_for(directory / 'children.json')
        identity = {'pid': os.getpid(), 'born': psutil.Process().create_time()}
        (directory / 'owner.json').write_text(json.dumps(identity), encoding='utf-8')
        time.sleep(60)


@pytest.mark.skipif(os.name != 'nt', reason='Windows last Job handle closure')
def test_owner_death_drains_job(tmp_path):
    import json
    import subprocess
    import sys
    import time
    import psutil

    command = [sys.executable, '-B', '-c',
               'import sys; from tests.test_t05b_controlled import owner_probe; owner_probe(sys.argv[1])',
               str(tmp_path)]
    with subprocess.Popen(command) as launcher:
        controller = None
        try:
            owner = json.loads(_wait_for(tmp_path / 'owner.json'))
            tree = json.loads(_wait_for(tmp_path / 'children.json'))
            controller = psutil.Process(owner['pid'])
            assert controller.create_time() == owner['born']
            started = time.monotonic()
            controller.kill()
            for item in tree:
                _assert_exited(item, started + 5)
            elapsed = time.monotonic() - started
            assert elapsed < 5
            launcher.wait(timeout=5)
        finally:
            if controller is not None and controller.is_running():
                controller.kill()
            if launcher.poll() is None:
                launcher.kill()
    _record('owner-death', {'owner': owner, 'members': tree, 'seconds': elapsed})


def test_first_manifest_is_complete_and_primary_exception_survives(tmp_path, monkeypatch):
    import json
    from pyteck.respecth import runner
    from pyteck.respecth.models import RunConfig

    output = tmp_path / 'run'
    monkeypatch.setattr(runner, 'project_root', lambda: tmp_path)
    monkeypatch.setattr(runner, 'prepare_run', lambda config: ([], [], []))

    def primary(*args, **kwargs):
        raise LookupError('original dispatch failure')

    def secondary(*args, **kwargs):
        raise OSError('secondary progress failure')

    original = runner.atomic_json
    first_manifest = []

    def inspect_publish(path, value):
        if path.name == 'manifest.json' and not first_manifest:
            first_manifest.append(dict(value))
        return original(path, value)

    monkeypatch.setattr(runner, 'atomic_json', inspect_publish)
    monkeypatch.setattr(runner, '_publish_progress', secondary)
    with pytest.raises(OSError, match='secondary progress failure') as failure:
        runner.run_project(RunConfig([], [], str(output), workers=1))
    assert failure.value.__notes__
    assert first_manifest[0]['workers'] == 1
    assert first_manifest[0]['pending_cases'] == 0
    assert first_manifest[0]['attempt_id']
    saved = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    assert saved['status'] == 'interrupted'

    from pyteck.respecth.workspace_locks import Guard

    close = Guard.close

    def close_then_fail(self):
        close(self)
        raise OSError('secondary output lock failure')

    monkeypatch.setattr(Guard, 'close', close_then_fail)
    monkeypatch.setattr(runner, '_run', primary)
    monkeypatch.setattr(runner, 'record_run_failure', secondary)
    with pytest.raises(LookupError, match='original dispatch failure') as failure:
        runner.run_project(RunConfig([], [], str(output), workers=1))
    assert 'secondary progress failure' in failure.value.__notes__[0]
    assert 'secondary output lock failure' in failure.value.__notes__[1]
    assert not (output / 'run.lock').exists()
