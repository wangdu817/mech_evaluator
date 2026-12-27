"""Configuration/UI and offline diagnostic isolation, without an Ansys import."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json

import pytest
import yaml
from streamlit.testing.v1 import AppTest

from pyteck.respecth.analysis_support import require_analysis_backend
from pyteck.respecth.ui_backend import invalidate_prepared

SCRIPT = """
import streamlit as st
import yaml
from pyteck.respecth.ui_backend import render_backend_controls
st.session_state.setdefault('config_text', yaml.safe_dump({'datasets': [], 'solver': {'verify': True}}))
render_backend_controls(yaml.safe_load(st.session_state['config_text']), disabled=st.session_state.get('locked', False))
"""


def test_controls_update_yaml_invalidate_precheck_and_sync_import():
    app = AppTest.from_string(SCRIPT, default_timeout=30).run()
    assert not app.exception
    assert app.selectbox[0].value == 'cantera'
    app.session_state['checked_text'] = 'old'
    app.selectbox[0].select('chemkin').run()
    assert not app.exception
    config = yaml.safe_load(app.session_state['config_text'])
    assert config['solver']['backend'] == 'chemkin'
    assert config['solver']['chemkin']['max_workers'] == 1
    assert 'checked_text' not in app.session_state
    app.text_input[0].input('252').run()
    assert yaml.safe_load(app.session_state['config_text'])['solver']['chemkin']['version'] == '252'
    # A newly imported config wins over old widget/session values.
    app.session_state['config_text'] = yaml.safe_dump({'solver': {'backend': 'cantera', 'verify': False}})
    app.run()
    assert app.selectbox[0].value == 'cantera'
    assert not app.exception


def test_controls_lock_during_run_and_doctor_only_on_click():
    app = AppTest.from_string(SCRIPT, default_timeout=30).run()
    app.selectbox[0].select('chemkin').run()
    assert 'chemkin_doctor_result' not in app.session_state
    app.session_state['locked'] = True
    app.run()
    assert app.selectbox[0].disabled
    assert all(x.disabled for x in app.text_input)
    assert all(x.disabled for x in app.number_input)
    assert app.button[0].disabled


def test_invalidate_does_not_change_running_result_or_input():
    state = {'checked_text': 'x', 'prepared_cases': [], 'run_config': {}, 'loaded_run': object(), 'config_text': 'yaml'}
    loaded = state['loaded_run']
    invalidate_prepared(state)
    assert state == {'loaded_run': loaded, 'config_text': 'yaml'}


def test_chemkin_dispatch_never_calls_cantera_native_solver():
    from pyteck.respecth import analysis, native_analysis
    from pyteck.respecth.backends import analysis as chemkin_analysis
    case = SimpleNamespace(config={'backend': 'chemkin'})
    require_analysis_backend(case)
    with patch.object(chemkin_analysis, 'compute_sensitivity', return_value={'backend':'chemkin'}) as method:
        assert analysis.compute_sensitivity(case, None, 'target', [], Path('missing')) == {'backend':'chemkin'}
        method.assert_called_once()
    with pytest.raises(ValueError, match='Cantera-specific'):
        native_analysis.native_reactor(case, None, [], False, Path('missing'), 0.)
    require_analysis_backend(SimpleNamespace(config={}))

def test_saved_project_materializes_native_inputs_and_rewrites(tmp_path):
    from pyteck.respecth import project_repository as storage
    run = tmp_path / '.cache/sessions/input/simulation'
    run.mkdir(parents=True)
    native = tmp_path / 'native'; native.mkdir()
    chem = native / 'gas.inp'; chem.write_text('ELEMENTS H END')
    yaml_input = native / 'gas.yaml'; yaml_input.write_text('phases: []')
    from pyteck.respecth.models import file_hash
    mechanism = {'path': str(yaml_input), 'species': [], 'sha256': 'mechanism',
        'provenance': {'backend_inputs': {'chemkin': {'chem': {'path': str(chem), 'sha256': file_hash(chem)}}}}}
    (run / 'manifest.json').write_text(json.dumps({'cases': [{'mechanism': mechanism}], 'results': []}))
    revision = storage.save_revision(tmp_path, 'native', run_output=run)
    saved = storage.materialize_revision(revision, tmp_path / 'session')
    data = json.loads((saved / 'runs/main/manifest.json').read_text())
    copied = Path(data['cases'][0]['mechanism']['provenance']['backend_inputs']['chemkin']['chem']['path'])
    chem.unlink()
    assert copied.is_relative_to(saved)
    assert copied.read_text() == 'ELEMENTS H END'


