from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pytest
from threadpoolctl import threadpool_limits

from pyteck.respecth.history_io import IgnitionHistory
from pyteck.respecth.models import RunConfig
from pyteck.respecth.runner import prepare_run
from pyteck.respecth.solvers import extract_ignition, simulate_case


def test_short_steps_keep_signal_but_bound_full_state_rows(tmp_path):
    count = 12000
    phase = SimpleNamespace(X=np.array([.2, .8]), Y=np.array([.1, .9]),
                            concentrations=np.array([1., 2.]), P=101325.)
    reactor = SimpleNamespace(phase=phase, T=1000., volume=1.)
    history = IgnitionHistory(tmp_path, 2, .0001, lambda r: r.T, 'd/dt max', 'K')
    times = np.arange(count) * 1e-7
    values = 1000 + 1000 / (1 + np.exp(-(times - .0005) / .00002))
    try:
        for t, value in zip(times, values):
            reactor.T = value
            history.record(reactor, t)
        history.complete_sampling()
        assert len(history['time']) <= 20
        np.testing.assert_array_equal(history['ignition_time'][:], times)
        np.testing.assert_array_equal(history['ignition_signal'][:], values)
        assert history['time'][0] == times[0] and history['time'][-1] == times[-1]
        assert np.all(np.diff(history['time'][:]) > 0)
        assert extract_ignition(history['ignition_time'], history['ignition_signal'],
                                'd/dt max', {}) == extract_ignition(times, values, 'd/dt max', {})
        peak = np.argmax(np.gradient(values, times, edge_order=2))
        assert all(t in history['time'][:] for t in times[peak-2:peak+3])
    finally:
        history.close()
    assert not list(tmp_path.glob('*.tmp'))


@pytest.fixture(scope='module')
def ignition_case(tmp_path_factory):
    root = Path(__file__).resolve().parents[1]
    config = RunConfig([str(root/'examples/respecth/synthetic-ignition.xml')],
        [{'id': 'h2o2', 'path': str(root/'examples/respecth/mechanisms/h2o2.yaml')}],
        str(tmp_path_factory.mktemp('ignition-prepare')))
    _, cases, _ = prepare_run(config)
    case = next(c for c in cases if c.condition.temperature == 1100)
    return replace(case, config={**case.config, 'verify': False, 'time_end': .002})


@pytest.mark.parametrize('target', ['temperature', 'p', 'OH'])
def test_sampling_preserves_actual_ignition_signal_and_delay(ignition_case, tmp_path, target):
    case = replace(ignition_case, config={**ignition_case.config,
        'ignition_type': {'target': target, 'type': 'd/dt max'}, 'ignition_write_interval': .0001})
    full = replace(case, config={**case.config, '_full_ignition_history': True})
    with threadpool_limits(limits=1):
        reference = simulate_case(full, tmp_path/'full')
        sampled = simulate_case(case, tmp_path/'sampled')
    assert reference.status == sampled.status == 'success', (reference.reason, sampled.reason)
    assert reference.predictions == sampled.predictions
    with h5py.File(reference.history_path) as dense, h5py.File(sampled.history_path) as sparse:
        np.testing.assert_array_equal(dense['time'][:], sparse['ignition_time'][:])
        np.testing.assert_array_equal(dense['ignition_signal'][:], sparse['ignition_signal'][:])
        assert len(sparse['time']) < len(dense['time']) / 10
        assert sparse['time'][-1] == dense['time'][-1]
        np.testing.assert_array_equal(sparse['mass_fractions'][-1], dense['mass_fractions'][-1])
        assert sparse.attrs['trajectory_sampling_interval'] == .0001


def test_sampled_trajectory_rebuild_requests_full_states(ignition_case, tmp_path, monkeypatch):
    from pyteck.respecth import analysis_reconstruction as module
    from pyteck.respecth.models import CaseResult
    source = tmp_path/'sampled.h5'
    with h5py.File(source, 'w') as stream:
        stream.attrs['trajectory_sampling_interval'] = .0001
    result = CaseResult('case', 'success', {'delay': .0001}, history_path=str(source))
    called = []
    def rebuild(case, directory, cancel):
        called.append(case.config.get('_full_ignition_history'))
        return replace(result, history_path=str(Path(directory)/'full.h5'))
    monkeypatch.setattr(module, 'simulate_case', rebuild)
    monkeypatch.setattr('pyteck.respecth.runner.project_root', lambda: tmp_path)
    preview = module.preview_reconstruction(ignition_case, result)
    assert preview["solve_count"] == 1
    with module.full_trajectory(ignition_case, result, confirmation=preview["confirmation"]):
        assert called == [True]
    assert not ignition_case.config.get('_full_ignition_history')


def test_legacy_verify_true_does_not_repeat_the_solve(ignition_case, tmp_path, monkeypatch):
    from pyteck.respecth import solvers
    original = solvers.SOLVERS['ignition']
    calls = []
    def counted(case):
        calls.append(case.id)
        return original(case)
    monkeypatch.setitem(solvers.SOLVERS, 'ignition', counted)
    case = replace(ignition_case, config={**ignition_case.config,'verify':True})
    result = simulate_case(case, tmp_path)
    assert result.status == 'success'
    assert calls == [case.id]
    assert result.validation['method'] == 'solver_completion'
