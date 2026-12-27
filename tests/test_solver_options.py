from types import SimpleNamespace
from pathlib import Path

import cantera as ct
import pytest

from pyteck.respecth.backends.config import validate_backend_config
from pyteck.respecth.cases import dataset_config
from pyteck.respecth.models import DEFAULT_SOLVER, REACTOR_NET_DEFAULTS
from pyteck.respecth.solvers import RKDSimulation
from pyteck.respecth.ui_solver_controls import update_solver_options


@pytest.mark.parametrize('linear_solver', ['dense', 'adaptive_preconditioned'])
def test_controls_reach_actual_integrator(linear_solver):
    simulation = object.__new__(RKDSimulation)
    simulation.config = {**DEFAULT_SOLVER, **REACTOR_NET_DEFAULTS,
        'linear_solver': linear_solver, 'max_order': 2,
        'max_err_test_fails': 12, 'max_steps': 30000, 'max_time_step': 1e-7}
    gas = ct.Solution(yaml=(Path(ct.__file__).parent / 'data' / 'h2o2.yaml').read_text(encoding='utf-8'))
    gas.TPX = 1000, ct.one_atm, 'H2:2,O2:1,AR:7'
    reactor = simulation.reactor_class()(gas, clone=True)
    net = simulation.network(reactor)
    net.max_time_step = simulation.time_step_limit(1e-6)
    net.advance(1e-6)
    assert net.max_time_step == 1e-7
    assert net.solver_stats['last_order'] <= 2
    assert net.max_steps == 30000
    assert net.linear_solver_type == ('DENSE' if linear_solver == 'dense' else 'GMRES')
    if linear_solver == 'adaptive_preconditioned':
        assert net.solver_stats['prec_solves'] > 0


def test_apply_preserves_config_and_unchanged_defaults():
    original = {'solver': {'verify': True}, 'datasets': ['a.xml']}
    assert update_solver_options(original, {'linear_solver': 'dense', 'max_order': 5}) == {'solver': {}, 'datasets': ['a.xml']}
    revised = update_solver_options(original,
        {'linear_solver': 'adaptive_preconditioned', 'max_order': 2})
    assert revised['solver']['linear_solver'] == 'adaptive_preconditioned'
    assert revised['solver']['max_order'] == 2
    assert original['solver'] == {'verify': True}


def test_mixed_batch_applies_reactornet_options_to_reactors():
    config = SimpleNamespace(solver={'linear_solver': 'adaptive_preconditioned', 'max_order': 2},
                             dataset_configs={})
    flame = SimpleNamespace(path='a.xml', id='a', kind='flame')
    reactor = SimpleNamespace(path='b.xml', id='b', kind='jsr')
    assert 'linear_solver' not in dataset_config(flame, config)
    assert 'max_order' not in dataset_config(flame, config)
    assert dataset_config(reactor, config)['linear_solver'] == 'adaptive_preconditioned'
    assert dataset_config(reactor, config)['max_order'] == 2


@pytest.mark.parametrize('settings', [
    {'max_order': 6}, {'max_order': True}, {'max_err_test_fails': 0},
    {'max_steps': 1.5}, {'max_time_step': -1}, {'max_time_step': float('nan')},
])
def test_invalid_options_rejected(settings):
    with pytest.raises(ValueError):
        validate_backend_config(settings)
