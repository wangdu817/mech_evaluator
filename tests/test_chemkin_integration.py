"""Explicitly enabled, licensed comparisons; native failures must fail tests."""
from dataclasses import replace
from pathlib import Path
import os

import pytest

from pyteck.respecth.models import RunConfig
from pyteck.respecth.runner import prepare_run
from pyteck.respecth.solvers import simulate_case

pytestmark = pytest.mark.chemkin_integration
ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / 'examples/respecth'


@pytest.fixture(scope='module')
def chemkin_environment():
    if os.environ.get('PYTECK_CHEMKIN_INTEGRATION') != '1':
        pytest.skip('Set PYTECK_CHEMKIN_INTEGRATION=1 to enable licensed native tests')
    from pyteck.respecth.backends.environment import doctor
    report = doctor()
    if not report.get('available'):
        pytest.skip('Chemkin environment unavailable: ' + report.get('reason', 'unknown'))
    return report


@pytest.mark.parametrize('kind,filename', [
    ('pfr', 'synthetic-pfr.xml'), ('jsr', 'synthetic-jsr.xml'),
    ('ignition', 'synthetic-ignition.xml'), ('profile', 'synthetic-time-profile.xml'),
    ('flame', 'synthetic-flame.xml'), ('burner_profile', 'synthetic-burner-profile.xml'),
])
def test_native_matches_cantera(kind, filename, chemkin_environment, tmp_path, monkeypatch):
    if not chemkin_environment.get('capabilities', {}).get(kind, False):
        pytest.skip(chemkin_environment.get('capability_reasons', {}).get(kind, 'Native model unavailable'))
    monkeypatch.setenv('PYTECK_WORKSPACE', str(tmp_path))
    config = RunConfig(
        datasets=[str(EXAMPLES / filename)],
        mechanisms=[{'id': 'hydrogen', 'path': str(EXAMPLES / 'mechanisms/h2o2.yaml')}],
        output=str(tmp_path / 'native'), solver={'backend': 'chemkin', 'verify': True},
        grid={'enabled': False}, workers=1, flame_workers=1)
    _, cases, _ = prepare_run(config)
    case = next(c for c in cases if c.kind == kind and c.role == 'scoring')
    assert not case.issues, case.issues
    native = simulate_case(case, config.output)
    assert native.status == 'success', native.reason
    reference_case = replace(case, config={**case.config, 'backend': 'cantera'})
    reference = simulate_case(reference_case, tmp_path / 'reference')
    assert reference.status == 'success', reference.reason
    for target in case.targets:
        key = target['key']
        absolute = 1e-6 if target['units'] in {'mol/m3', 'mol/cm3'} else 1e-8
        tolerance = .05 if kind in {'flame', 'burner_profile'} else .02
        assert native.predictions[key] == pytest.approx(
            reference.predictions[key], rel=tolerance, abs=absolute)
