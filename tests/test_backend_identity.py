from copy import deepcopy
from pathlib import Path

from pyteck.respecth.backend_identity import mechanism_backend_identity, solver_identity
from types import SimpleNamespace


def test_default_and_explicit_cantera_identity():
    assert solver_identity({'rtol': 1e-9}) == solver_identity({'rtol': 1e-9, 'backend': 'cantera'})


def test_mechanism_identity_uses_scientific_inputs_not_native_logs():
    inputs = {'scientific_identity': {'inputs': {'chem': 'abc'}, 'conversion': 'yaml2ck'},
              'conversion_log': '/first/conversion.log', 'summaryfile': '/first/summary.out'}
    mechanism = SimpleNamespace(provenance={'backend_inputs': {'chemkin': inputs}})
    first = mechanism_backend_identity(mechanism, 'chemkin')
    inputs.update(conversion_log='/second/log', summaryfile='/second/summary.out')
    assert mechanism_backend_identity(mechanism, 'chemkin') == first
    inputs['scientific_identity']['inputs']['chem'] = 'changed'
    assert mechanism_backend_identity(mechanism, 'chemkin') != first


def test_chemkin_machine_controls_excluded_versions_retained():
    first = {'backend': 'chemkin', 'rtol': 1e-9,
             'chemkin': {'ansys_dir': '/a', 'max_workers': 1, 'timeout_seconds': 10},
             '_backend_runtime': {'package_version': '0.2', 'chemkin_version': '252',
                                  'installation': '/a', 'capabilities': {'pfr': True}}}
    other = deepcopy(first)
    other['chemkin'] = {'ansys_dir': '/b', 'max_workers': 4, 'timeout_seconds': 99}
    other['_backend_runtime']['installation'] = '/b'
    assert solver_identity(first) == solver_identity(other)
    other['_backend_runtime']['chemkin_version'] = '261'
    assert solver_identity(first) != solver_identity(other)
    other = deepcopy(first)
    other['rtol'] = 1e-10
    assert solver_identity(first) != solver_identity(other)
