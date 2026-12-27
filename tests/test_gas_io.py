"""Mechanism paths must not depend on Cantera resolving a Unicode cwd."""
from pathlib import Path
import shutil

import cantera as ct
import pytest

from pyteck.gas_io import load_gas


def test_mechanism_outside_unicode_working_directory(tmp_path, monkeypatch):
    # Keep external imports working as well as self-contained converted YAML.
    reference = Path(__file__).resolve().parents[1] / 'examples/respecth/mechanisms/h2o2.yaml'
    shutil.copyfile(reference, tmp_path / 'species.yaml')
    mechanism = tmp_path / '机制.yaml'
    mechanism.write_text(reference.read_text(), encoding='utf-8')
    working = tmp_path / '中文工作目录'
    working.mkdir()
    monkeypatch.chdir(working)
    gas = load_gas(mechanism)
    assert gas.n_species == 10
    assert gas.n_reactions == 29


def test_missing_mechanism_has_actionable_error(tmp_path):
    with pytest.raises(FileNotFoundError, match='Mechanism file does not exist'):
        load_gas(tmp_path / 'missing.yaml')
