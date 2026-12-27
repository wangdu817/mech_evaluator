"""Offline checks for optional native backend controls and process isolation."""
from pathlib import Path
import importlib.metadata
import os
import sys

import pytest

from pyteck.respecth.backends.config import backend_name, validate_backend_config
from pyteck.respecth.backends.environment import doctor
from pyteck.respecth.backends.process import child_environment, NativeExecutionError, run_native


def test_defaults_and_normalized_cantera():
    assert validate_backend_config({}) == validate_backend_config({'backend':'cantera'})
    assert backend_name({}) == 'cantera'
    assert 'ansys.chemkin.core' not in sys.modules


@pytest.mark.parametrize('options', [
    {'max_workers':True}, {'max_workers':0}, {'max_workers':1.1},
    {'timeout_seconds':False}, {'timeout_seconds':float('nan')}, {'timeout_seconds':0},
    {'version':252}, {'version':'bad'}, {'ansys_dir':'anything'}, {'unknown':1},
])
def test_invalid_options(options):
    with pytest.raises(ValueError):
        validate_backend_config({'backend':'chemkin','chemkin':options})


@pytest.mark.parametrize('settings', [
    {'rtol': True}, {'atol': float('nan')}, {'width': float('inf')},
    {'max_time': 0}, {'time_end': -1}, {'history_min_intervals': 1.5},
    {'ignition_min_intervals': False}, {'flame_max_rounds': 0},
    {'validation_absolute': -1},
])
def test_invalid_shared_numeric_controls(settings):
    with pytest.raises(ValueError):
        validate_backend_config({'backend': 'chemkin', **settings})
    with pytest.raises(ValueError):
        validate_backend_config({'backend': 'chemkin'}, {'dataset': settings})


def test_dataset_controls_preserve_global_backend_constraints():
    with pytest.raises(ValueError, match='adaptive_preconditioned'):
        validate_backend_config({'backend': 'chemkin'},
                                {'dataset': {'linear_solver': 'adaptive_preconditioned'}})
    assert validate_backend_config({'validation_absolute': 0})['validation_absolute'] == 0


def test_dataset_cannot_override_backend():
    with pytest.raises(ValueError, match='global'):
        validate_backend_config({}, {'xml':{'backend':'chemkin'}})
    with pytest.raises(ValueError):
        validate_backend_config({'backend':'chemkin','linear_solver':'adaptive_preconditioned'})


def test_local_environment_and_relative_installation(tmp_path):
    before = dict(os.environ)
    settings = validate_backend_config({'backend':'chemkin','chemkin':{
        'version':'252','ansys_dir':'ansys'}}, base=tmp_path)
    assert settings['chemkin']['ansys_dir'] == str((tmp_path/'ansys').resolve())
    env = child_environment(settings['chemkin'])
    assert env['PYCK_CHEMKIN_VER'] == '252'
    assert env['ANSYS252_DIR'] == str((tmp_path/'ansys').resolve())
    assert dict(os.environ) == before


def test_missing_package_is_reported_without_import(monkeypatch):
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)
    monkeypatch.setattr(importlib.metadata, 'version', missing)
    assert doctor()['reason_code'] == 'package_missing'
    assert 'ansys.chemkin.core' not in sys.modules


def test_cancel_before_native_start(tmp_path):
    marker = tmp_path/'CANCEL'
    marker.touch()
    with pytest.raises(NativeExecutionError) as error:
        run_native('probe', {}, {}, tmp_path/'work', cancel_file=marker)
    assert error.value.reason_code == 'cancelled'


def test_native_timeout_and_systemexit_are_contained(tmp_path, monkeypatch):
    from pyteck.respecth.backends import process
    monkeypatch.setattr(process, '_CHILD', 'import time; time.sleep(60)')
    with pytest.raises(NativeExecutionError) as error:
        run_native('probe', {}, {}, tmp_path/'timeout', timeout=.05)
    assert error.value.reason_code == 'timeout'
    monkeypatch.setattr(process, '_CHILD', 'raise SystemExit(7)')
    with pytest.raises(NativeExecutionError) as error:
        run_native('probe', {}, {}, tmp_path/'exit', timeout=10)
    assert error.value.reason_code == 'native_crash'
    assert error.value.returncode == 7


def test_invalid_native_response_is_not_success(tmp_path, monkeypatch):
    from pyteck.respecth.backends import process
    monkeypatch.setattr(process, '_CHILD', 'pass')
    with pytest.raises(NativeExecutionError) as error:
        run_native('probe', {}, {}, tmp_path/'invalid', timeout=10)
    assert error.value.reason_code == 'invalid_response'
