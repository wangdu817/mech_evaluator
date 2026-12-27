import json
import multiprocessing
import os
import threading
import time
from dataclasses import replace
from pathlib import Path

from pyteck.respecth.models import CaseResult
from pyteck.respecth.run_ownership import request_skip_case
from tests.test_t05b_controlled import staged_success
from pyteck.respecth.task_executor import TaskExecutor


def _publish_ready(path):
    pending = path.with_name(path.name + ".tmp")
    pending.write_text(str(os.getpid()), encoding="ascii")
    pending.replace(path)


def execute_probe(case, output='', cancel=''):
    if case['id'] == 'slow':
        _publish_ready(Path(output) / 'ready')
        time.sleep(60)
    else:
        if output:
            _publish_ready(Path(output) / f"{case['id']}.ready")
        time.sleep(case.get('delay', .3))
    if case.get('targets'):
        return staged_success(case, output, {target['key']: 0. for target in case['targets']})
    return CaseResult(case['id'], 'success', metadata={'pid': os.getpid()})


def test_skip_stops_only_selected_process_and_reuses_slot(tmp_path):
    with TaskExecutor(2, multiprocessing.get_context('spawn')) as pool:
        slow = pool.submit(execute_probe, {'id': 'slow'}, str(tmp_path))
        healthy = pool.submit(execute_probe, {'id': 'healthy', 'delay': 3}, str(tmp_path))
        deadline = time.monotonic() + 30
        while (not (tmp_path / 'ready').exists() or not (tmp_path / 'healthy.ready').exists()) and time.monotonic() < deadline:
            time.sleep(.02)
        assert (tmp_path / 'ready').exists()
        assert (tmp_path / 'healthy.ready').exists() and not healthy.done()
        healthy_pid = int((tmp_path / 'healthy.ready').read_text())
        skipped_pid = int((tmp_path / 'ready').read_text())
        assert pool.skip_case(run_id=pool.run_id, attempt_id=pool.attempt_id,
                              task_id=slow.identity.task_id, case_id='slow')
        assert slow.result().status == 'skipped'
        assert slow.result().metadata['reason_code'] == 'user_skipped'
        assert skipped_pid not in pool._processes
        assert healthy_pid in pool._processes
        assert not pool.skip_case(run_id=pool.run_id, attempt_id=pool.attempt_id,
                                  task_id=slow.identity.task_id, case_id='missing')
        next_case = pool.submit(execute_probe, {'id': 'next'})
        assert next_case.result(timeout=30).status == 'success'
        assert healthy.result().status == 'success'
        assert not pool.skip_case(run_id=pool.run_id, attempt_id=pool.attempt_id,
                                  task_id=healthy.identity.task_id, case_id='healthy')


def test_skip_request_rejects_old_batch_and_completed_case(tmp_path):
    (tmp_path / 'run.lock').write_text(json.dumps({
        'pid': os.getpid(), 'thread': threading.get_ident()}))
    (tmp_path / 'progress.json').write_text(json.dumps({
        'created_utc': 'new', 'status': 'running', 'supports_case_skip': True,
        'active': [{'id': 'slow'}]}))
    assert not request_skip_case(tmp_path, 'slow', run_created_utc='old')
    assert not request_skip_case(tmp_path, 'finished', run_created_utc='new')
    assert not request_skip_case(tmp_path, 'slow', run_created_utc='new')
    assert not (tmp_path / 'case-controls').exists()
    assert not (tmp_path / 'CANCEL').exists()


def test_runner_records_skip_and_finishes_other_cases(tmp_path, monkeypatch):
    from pyteck.respecth import runner, process_entry, memory_control, reporting
    from pyteck.respecth.models import RunConfig, SimulationCase, Mechanism
    from pyteck.respecth.reader import load_experiment
    root = Path(__file__).resolve().parents[1]
    experiment = load_experiment(root / 'examples/respecth/synthetic-pfr.xml')
    mechanism = Mechanism('test', 'mechanism.yaml', 'gas', 'hash', {}, [], True)
    group, series = experiment.groups[0], experiment.observations[0]
    sample = SimulationCase('slow', experiment.id, group.id, [0], 'pfr',
        group.conditions[0], mechanism, {}, [{'key': series.id, 'group_id': group.id,
        'quantity': series.quantity, 'species': series.species, 'units': series.units,
        'point_indices': [0]}])
    cases = [sample, replace(sample, id='healthy'), replace(sample, id='later'),
             replace(sample, id='dependent', predecessor='slow')]
    config = RunConfig([experiment.path], [], str(tmp_path), workers=2)
    monkeypatch.setattr(runner, 'project_root', lambda: tmp_path.parent)
    monkeypatch.setattr(runner, 'prepare_run', lambda config: ([experiment], cases, []))
    monkeypatch.setattr(process_entry, 'execute_case', execute_probe)
    monkeypatch.setattr(memory_control, 'pool_pressure', lambda pool: '')
    monkeypatch.setattr(memory_control, 'pool_recycle_reason', lambda pool: '')
    for name in ('render_figures', 'export_results', 'export_run_summary'):
        monkeypatch.setattr(reporting, name, lambda *args: None)
    requested = threading.Event()
    stop = threading.Event()
    def skip_when_running():
        while not stop.wait(.02):
            try:
                live = json.loads((tmp_path / 'progress.json').read_text())
                current = next((item for item in live['active'] if item['id'] == 'slow'), None)
                if current and list(tmp_path.glob('.attempts/*/*/work/ready')):
                    if request_skip_case(tmp_path, 'slow', run_id=live['run_id'],
                                         attempt_id=live['attempt_id'], task_id=current['task_id']):
                        requested.set()
                        return
            except (OSError, ValueError):
                continue
    requester = threading.Thread(target=skip_when_running, daemon=True)
    requester.start()
    try:
        manifest = runner.run_project(config)
    finally:
        stop.set()
        requester.join(2)
    assert requested.is_set()
    assert manifest['status'] == 'completed'
    results = {result['case_id']: result for result in manifest['results']}
    assert results['slow']['status'] == 'skipped'
    assert results['healthy']['status'] == results['later']['status'] == 'success'
    assert results['dependent']['metadata']['reason_code'] == 'predecessor_skipped'
    assert json.loads((tmp_path / 'cache/slow.json').read_text())['status'] == 'skipped'
    assert not (tmp_path / 'CANCEL').exists()


def progress_page(output):
    import streamlit as st
    from pyteck.respecth.app import _progress_panel
    st.session_state['output'] = output
    _progress_panel()


def test_live_gui_submits_skip_for_selected_case_after_refresh(tmp_path, monkeypatch):
    import sys
    from streamlit.testing.v1 import AppTest
    # AppTest changes __main__.__file__; restore it before later spawn tests.
    main = sys.modules['__main__']
    monkeypatch.setattr(main, '__file__', main.__file__)
    (tmp_path / 'run.lock').write_text(json.dumps({
        'pid': os.getpid(), 'thread': threading.get_ident()}))
    live = {'created_utc': 'batch', 'status': 'running', 'supports_case_skip': True, 'xml_count': 2,
        'mechanisms': ['model'], 'completed_cases': 0, 'total_cases': 2,
        'pending_cases': 0, 'status_counts': {}, 'active': [
            {'id': name, 'XML': f'{name}.xml', 'mechanism': 'model', 'group_id': 'dg1',
             'kind': 'jsr', 'condition': {'temperature': 800, 'pressure': 101325},
             'point_indices': [0]} for name in ('pw_phi1', 'pw_phi2')]}
    (tmp_path / 'progress.json').write_text(json.dumps(live))
    app = AppTest.from_function(progress_page, args=(str(tmp_path),), default_timeout=30).run()
    assert not app.exception
    assert app.button(key='skip_running_case_submit').disabled
    assert any('pw_phi2.xml' in option and '800' in option for option in app.selectbox[0].options)
    app.selectbox[0].select('pw_phi2').run()
    app.button(key='skip_running_case_submit').click().run()
    assert not app.exception
    assert not (tmp_path / 'case-controls').exists()


def test_skipped_case_is_pending_on_next_run(tmp_path):
    from types import SimpleNamespace
    from pyteck.respecth.workload import preview_workload
    from pyteck.respecth.atomic_io import atomic_json
    atomic_json(tmp_path / 'cache/skip.json', {
        'case_id': 'skip', 'status': 'skipped', 'metadata': {'reason_code': 'user_skipped'}})
    case = SimpleNamespace(id='skip', mechanism=SimpleNamespace(id='model'),
                           role='scoring', issues=[], targets=[{'key': 'X'}])
    config = SimpleNamespace(output=str(tmp_path), reuse_results=[], retry_failed=False)
    assert preview_workload([case], config)['totals']['new_solves'] == 1
