import json
from concurrent.futures.process import BrokenProcessPool

def test_failure_keeps_legacy_pending_resumable(tmp_path):
    from pyteck.respecth import runner

    record = dict(status='running', results=[{'case_id': 'a', 'status': 'solver_failed'}],
                  cases=[{'id': 'a'}, {'id': 'b'}])
    (tmp_path / 'manifest.json').write_text(json.dumps(record), encoding='utf-8')
    runner.record_run_failure(tmp_path, 'original error')
    saved = json.loads((tmp_path / 'manifest.json').read_text(encoding='utf-8'))
    assert saved['status'] == 'interrupted'
    assert saved['pending_cases'] == 1
    assert saved['reason'] == 'original error'
    assert [result['case_id'] for result in saved['results']] == ['a']


def test_worker_crash_does_not_interrupt_batch(tmp_path, monkeypatch):
    from functools import partial
    from tests.test_t05b_controlled import InlineSlot, staged_success
    from dataclasses import replace
    from pathlib import Path
    from pyteck.respecth import runner, memory_control, process_entry, reporting
    from pyteck.respecth.models import RunConfig, Mechanism, SimulationCase
    from pyteck.respecth.reader import load_experiment
    root = Path(__file__).resolve().parents[1]
    experiment = load_experiment(root / 'examples/respecth/synthetic-pfr.xml')
    group, series = experiment.groups[0], experiment.observations[0]
    mechanism = Mechanism('test', 'test.yaml', 'gas', 'hash', {}, [], True)
    sample = SimulationCase('crash', experiment.id, group.id, [0], 'pfr',
        group.conditions[0], mechanism, {}, [{'key': series.id, 'group_id': group.id,
        'quantity': series.quantity, 'species': series.species, 'units': series.units,
        'point_indices': [0]}])
    cases = [sample] + [replace(sample, id=f'healthy-{i}') for i in range(20)]
    def execute(data, *_):
        if data['id'] == 'crash':
            raise BrokenProcessPool('simulated native crash')
        return staged_success(data, _[0], {series.id: 0.})
    monkeypatch.setattr(runner, 'TaskExecutor', partial(runner.TaskExecutor, worker_factory=InlineSlot))
    monkeypatch.setattr(runner, 'project_root', lambda: tmp_path.parent)
    monkeypatch.setattr(runner, 'prepare_run', lambda config: ([experiment], cases, []))
    monkeypatch.setattr(process_entry, 'execute_case', execute)
    monkeypatch.setattr(memory_control, 'pool_pressure', lambda _: '')
    monkeypatch.setattr(memory_control, 'pool_recycle_reason', lambda _: '')
    for name in ('render_figures', 'export_results', 'export_run_summary'):
        monkeypatch.setattr(reporting, name, lambda *args: None)
    manifest = runner._run(RunConfig([experiment.path], [], str(tmp_path), workers=2), tmp_path, None, None)
    assert manifest['status'] == 'completed'
    assert len(manifest['results']) == 21
    assert manifest['results'][0]['status'] == 'indeterminate'
    assert all(result['status'] == 'success' for result in manifest['results'][1:])
    assert len(manifest['execution']['worker_crashes']) == 1
    resumed = runner._run(RunConfig([experiment.path], [], str(tmp_path), workers=2), tmp_path, None, None)
    assert resumed['submitted_cases'] == []
    assert resumed['results'][0]['status'] == 'indeterminate'
