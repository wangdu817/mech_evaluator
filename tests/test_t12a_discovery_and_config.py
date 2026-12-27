import builtins
import importlib.abc
import json
import os
import subprocess
import sys

import pytest

from pyteck.respecth.backends.config import backend_name, validate_backend_config


MODELS = ('ignition', 'profile', 'pfr', 'jsr', 'flame', 'burner_profile')
EXES = ('chem.exe', 'tran.exe', 'GetSolution.exe', 'CKReactorGenericClosed.exe',
        'CKReactorGenericPSR.exe', 'CKReactorFreelyPropagatingFlame.exe',
        'CKReactorBurnerStabilizedFlame.exe')


@pytest.fixture
def blocked_processes_and_pychemkin(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail('Process creation is forbidden on this path')

    class NoAnsys(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.startswith('ansys.chemkin'):
                pytest.fail('PyChemkin import attempted')

    original = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name.startswith('ansys.chemkin'):
            pytest.fail('PyChemkin import attempted')
        return original(name, *args, **kwargs)

    monkeypatch.setattr(sys, 'meta_path', [NoAnsys(), *sys.meta_path])
    monkeypatch.setattr(builtins, '__import__', guarded_import)
    monkeypatch.setattr(subprocess, 'Popen', deny)
    monkeypatch.setattr(os, 'system', deny)
    if os.name == 'nt':
        import _winapi

        monkeypatch.setattr(_winapi, 'CreateProcess', deny)


def fake_install(root, version='252', declared=None):
    release = root / f'v{version}'
    home = release / 'reaction' / 'chemkin.win64'
    folder = home / 'bin'
    folder.mkdir(parents=True)
    (home / 'data').mkdir()
    (home / 'data' / 'chemkindata.dtd').write_bytes(b'dtd')
    value = declared or version
    (folder / 'run_chemkin_env_setup.bat').write_text(
        f'@echo off\nrem Chemkin version {value[:-1]}.{value[-1]}\n'
        'set ANSYSLMD_LICENSE_FILE=1055@private-license.example\n'
        'set PASSWORD=private-token\n', encoding='ascii')
    for name in EXES:
        (folder / name).write_bytes(f'{version} {name}'.encode('ascii'))
    return release, folder


@pytest.mark.parametrize('selector', ('version', 'reaction', 'home', 'bin', 'exe'))
def test_read_only_explicit_location(tmp_path, selector, blocked_processes_and_pychemkin):
    from pyteck.respecth.backends.chemkin_cli import doctor_chemkin_cli

    root, bin_path = fake_install(tmp_path / 'PrivateUser')
    location = dict(version=root, reaction=root / 'reaction', home=bin_path.parent,
                    bin=bin_path, exe=bin_path / EXES[3])[selector]
    report = doctor_chemkin_cli({'location': location, 'version': '252'}, environ={})
    assert report['code'] == 'ok'
    assert report['actual_version'] == '252'
    assert report['source'] == 'explicit'
    assert len(report['build_id']) == 64
    assert all(report['components'][name]['present'] for name in EXES)
    assert set(report['capabilities']) == set(MODELS)
    for capability in report['capabilities'].values():
        assert capability['files_present'] is True
        assert capability['env_ready'] is False
        assert capability['license_status'] == 'unknown'
        assert capability['qualified'] is capability['production_enabled'] is False
        assert capability['reasons']
    public = json.dumps(report)
    for secret in ('PrivateUser', 'private-license.example', 'private-token', str(tmp_path)):
        assert secret not in public


def test_priority_auto_order_and_targets(tmp_path, blocked_processes_and_pychemkin):
    from pyteck.respecth.backends.chemkin_cli import doctor_chemkin_cli

    base = tmp_path / 'ANSYS Inc'
    old, _ = fake_install(base, '251')
    new, folder = fake_install(base, '252')
    fallback, _ = fake_install(base, '253')
    (old / 'ANSYS').mkdir()
    env = {'ANSYS251_DIR': str(old / 'ANSYS'), 'AWP_ROOT252': str(new),
           'ProgramFiles': str(tmp_path)}
    result = doctor_chemkin_cli(environ=env)
    assert result['actual_version'] == '252'
    assert [item['actual_version'] for item in result['candidates']] == ['252', '251', '253']
    assert doctor_chemkin_cli(bindings={'251': old}, environ=env)['actual_version'] == '251'
    assert doctor_chemkin_cli({'version': '253'}, environ=env)['actual_version'] == '253'
    (folder / EXES[3]).unlink()
    report = doctor_chemkin_cli({'location': new}, model='ignition', environ=env)
    assert report['code'] == 'installation_missing'
    assert not report['capabilities']['ignition']['files_present']
    assert report['capabilities']['jsr']['files_present']
    assert doctor_chemkin_cli(model='ignition', environ=env)['actual_version'] == '251'
    assert fallback.exists()


def test_invalid_explicit_never_falls_back(tmp_path, blocked_processes_and_pychemkin):
    from pyteck.respecth.backends.chemkin_cli import doctor_chemkin_cli

    root, _ = fake_install(tmp_path)
    result = doctor_chemkin_cli({'location': tmp_path / 'missing'},
                                environ={'AWP_ROOT252': str(root)})
    assert result['code'] == 'installation_missing'
    assert result['source'] == 'explicit'
    assert len(result['candidates']) == 1
    assert result['missing']


@pytest.mark.parametrize('requested,declared', [('252', '251'), ('251', '252')])
def test_version_mismatch(tmp_path, requested, declared, blocked_processes_and_pychemkin):
    from pyteck.respecth.backends.chemkin_cli import doctor_chemkin_cli

    install, _ = fake_install(tmp_path, declared=declared)
    result = doctor_chemkin_cli({'location': install, 'version': requested}, environ={})
    assert result['code'] == 'version_mismatch'
    assert result['actual_version'] == declared
    assert all(not cell['production_enabled'] for cell in result['capabilities'].values())


def test_imported_hint_ignored(tmp_path, blocked_processes_and_pychemkin):
    from pyteck.respecth.backends.chemkin_cli import doctor_chemkin_cli

    hinted, _ = fake_install(tmp_path, '251')
    local, _ = fake_install(tmp_path, '252')
    env = {'AWP_ROOT252': str(local)}
    result = doctor_chemkin_cli({'location': hinted}, config_origin='imported', environ=env)
    assert result['actual_version'] == '252' and result['source'] == 'environment'
    assert result['external_location_ignored']
    assert len(result['candidates']) == 1


@pytest.mark.parametrize('bad', [
    {'command': 'secret-command'}, {'location': 'cmd.exe /c whoami'},
    {'location': '"C:/v252/bin/CKReactorGenericClosed.exe" -i foo'},
    {'location': 'C:/v252 & whoami'}, {'version': 252}, {'version': '25.2'},
    {'max_workers': True}, {'max_workers': 0}, {'timeout_seconds': float('inf')},
    {'timeout_seconds': False}, {'retain_raw': []}, {'retain_raw': 'bad'},
])
def test_config_rejects_invalid_without_echoing_values(bad):
    with pytest.raises(ValueError, match='chemkin_cli') as exc:
        validate_backend_config({'backend': 'chemkin_cli', 'chemkin_cli': bad})
    assert 'secret-command' not in str(exc.value)


def test_backend_config_preserves_bindings_and_legacy_defaults(tmp_path):
    assert validate_backend_config({}) == {'backend': 'cantera', 'verify': False}
    options = {'version': '252', 'ansys_dir': str(tmp_path / 'ansys')}
    solver = validate_backend_config({'backend': 'chemkin_cli', 'chemkin': options,
                                      'chemkin_cli': {'location': 'install'}}, base=tmp_path)
    assert backend_name(solver) == 'chemkin_cli'
    assert solver['chemkin_cli'] == {'location': str(tmp_path / 'install'), 'max_workers': 1,
                                    'timeout_seconds': 1800, 'retain_raw': 'failed'}
    for backend in ('chemkin', 'cantera'):
        switched = validate_backend_config({**solver, 'backend': backend})
        assert switched['chemkin']['ansys_dir'] == str(tmp_path / 'ansys')
        assert switched['chemkin_cli'] == solver['chemkin_cli']
    with pytest.raises(ValueError, match='global'):
        validate_backend_config({}, {'test': {'chemkin_cli': {}}})



def test_missing_or_conflicting_version_declarations(tmp_path, blocked_processes_and_pychemkin):
    from pyteck.respecth.backends.chemkin_cli import doctor_chemkin_cli

    install, bin_path = fake_install(tmp_path)
    setup = bin_path / 'run_chemkin_env_setup.bat'
    setup.write_bytes(b'@echo off\r\nrem server=example.invalid\r\n')
    result = doctor_chemkin_cli({'location': install}, environ={})
    assert result['code'] == 'environment_failed'
    assert result['actual_version'] is None
    assert result['version_evidence']['runtime_observed'] is False
    setup.write_bytes(b'@set "CHEMKIN_VERS=25.2"\r\nset CHEMKIN_VERSION=25.1\r\n')
    result = doctor_chemkin_cli({'location': install}, environ={})
    assert result['code'] == 'version_mismatch'
    assert result['version_evidence']['setup_script'] == ['251', '252']


def test_unqualified_backend_does_not_fall_through_to_cantera(tmp_path, monkeypatch,
                                                             blocked_processes_and_pychemkin):
    from pyteck.respecth.models import Condition, Mechanism, SimulationCase
    from pyteck.respecth import solvers

    def deny(*args, **kwargs):
        pytest.fail('Cantera solver fallback attempted')

    monkeypatch.setitem(solvers.SOLVERS, 'ignition', deny)
    case = SimulationCase('id', 'e', 'g', [], 'ignition', Condition('T', 1000, 1000, 101325, {}),
                          Mechanism('m', '', 'gas', '', {}, [], False),
                          {'backend': 'chemkin_cli'}, [])
    result = solvers.simulate_case(case, output=tmp_path)
    assert result.status == 'invalid_input'
    assert 'chemkin_cli' in result.reason
    assert not list(tmp_path.rglob('*.h5'))


def test_native_selector_rejects_nonreactor_executables(tmp_path, blocked_processes_and_pychemkin):
    from pyteck.respecth.backends.chemkin_cli import doctor_chemkin_cli

    root, bin_path = fake_install(tmp_path)
    report = doctor_chemkin_cli({'location': bin_path / 'chem.exe'}, environ={'AWP_ROOT252': str(root)})
    assert report['code'] == 'installation_missing'
    assert report['reason'] == 'unsupported_location_layout'
    assert len(report['candidates']) == 1

