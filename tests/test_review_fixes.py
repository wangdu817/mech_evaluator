"""Regressions for portable projects, mechanism imports and recovery choices."""
import json
from pathlib import Path
import shutil

import pytest
from streamlit.testing.v1 import AppTest

from pyteck.gas_io import load_gas
from pyteck.respecth.project_repository import save_revision, materialize_revision
from pyteck.respecth.project_storage import new_session


@pytest.mark.parametrize('name', ['h2o2.yaml', 'air.yaml', 'gri30.yaml'])
def test_builtin_mechanism(name):
    assert load_gas(name).n_species > 0


def test_unicode_external_species(tmp_path):
    directory = tmp_path / '中文机理'
    directory.mkdir()
    sample = Path(__file__).parents[1] / 'examples/respecth/mechanisms/h2o2.yaml'
    shutil.copy2(sample, directory / 'species.yaml')
    path = directory / 'main.yaml'
    path.write_text('phases:\n- name: gas\n  thermo: ideal-gas\n  kinetics: gas\n'
                    '  species:\n  - species.yaml/species: all\n  reactions: none\n')
    assert load_gas(path).n_species == 10


def test_prepared_cache_checks_bytes_and_default_phase(tmp_path, monkeypatch):
    import cantera as ct
    from cantera.yaml2ck import convert
    from pyteck.respecth import cases

    species = {s.name: s for s in ct.Species.list_from_file('h2o2.yaml')}
    reaction = ct.Reaction({'H2': 1}, {'H': 2}, ct.ArrheniusRate(10., 0, 0))
    reaction.reversible = False
    gas = ct.Solution(thermo='ideal-gas', kinetics='gas',
                      species=[species['H2'], species['H']], reactions=[reaction])
    convert(gas, mechanism_path=tmp_path / 'chem.inp', thermo_path=tmp_path / 'therm.dat')
    settings = {'id': 'tiny', 'path': str(tmp_path / 'chem.inp'),
                'thermo': str(tmp_path / 'therm.dat'), 'prepared_dir': str(tmp_path / 'prepared')}
    first = cases.prepare_mechanism(settings)
    Path(first.path).write_text('broken derived YAML')
    repaired = cases.prepare_mechanism(settings)
    assert load_gas(repaired.path).n_species == 2
    assert first.sha256 == repaired.sha256
    monkeypatch.setattr(cases, 'load_gas', lambda *args: pytest.fail('valid cache was missed'))
    assert cases.prepare_mechanism(settings).sha256 == repaired.sha256


def test_portable_native_inputs_and_dataset_keys(tmp_path):
    from pyteck.respecth.models import file_hash
    source = tmp_path / 'source'
    source.mkdir()
    chemistry = source / 'chem.inp'
    chemistry.write_text('native chemistry')
    experiment = source / 'experiment.xml'
    experiment.write_text('<experiment/>')
    run = tmp_path / 'run'
    run.mkdir()
    mechanism = {'provenance': {'inputs': {}, 'backend_inputs': {'chemkin': {
        'chem': {'path': str(chemistry), 'sha256': file_hash(chemistry)}}}}}
    (run / 'manifest.json').write_text(json.dumps({'cases': [{'mechanism': mechanism}]}))
    revision = save_revision(tmp_path, 'portable', run_output=run, config={
        'datasets': [str(experiment)], 'dataset_configs': {str(experiment): {'rtol': 1e-8}}})
    view = materialize_revision(revision, tmp_path / 'session')
    import yaml
    draft = yaml.safe_load((view / 'draft.yaml').read_text())
    assert draft['datasets'][0] in draft['dataset_configs']
    data = json.loads((view / 'runs/main/manifest.json').read_text())
    archived = data['cases'][0]['mechanism']['provenance']['backend_inputs']['chemkin']['chem']
    chemistry.unlink()
    assert Path(archived['path']).read_text() == 'native chemistry'


def recovery_app(root):
    from pathlib import Path
    import streamlit as st
    from pyteck.respecth.ui_startup import render_startup_recovery
    st.session_state['workspace_root'] = root
    render_startup_recovery(Path(root))
    st.write('ready')


@pytest.mark.parametrize('action', ['startup_restore', 'startup_save', 'startup_discard'])
def test_startup_requires_choice(tmp_path, action):
    session = new_session(tmp_path)
    (session / 'result.bin').write_bytes(b'valuable result')
    app = AppTest.from_function(recovery_app, args=(str(tmp_path),), default_timeout=30).run()
    assert not app.exception and session.exists()
    app.text_input(key='startup_recovery_name').set_value('恢复项目').run()
    app.button(key=action).click().run()
    assert not app.exception, [item.message for item in app.exception]
    assert not app.error, [item.value for item in app.error]
    assert session.exists() == (action == 'startup_restore')
    if action == 'startup_save':
        assert list((tmp_path / 'projects').glob('*/project.json'))
