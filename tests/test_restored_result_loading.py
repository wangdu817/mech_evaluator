from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


def _app(tmpdir, source, analysis):
    from pathlib import Path
    from unittest.mock import patch
    import streamlit as st
    from pyteck.respecth import ui_loading

    st.session_state['loaded_output'] = str(Path(tmpdir) / 'old')
    st.session_state['session_workspace'] = str(Path(tmpdir) / 'session')
    st.session_state['analysis_directory'] = str(analysis)
    st.session_state['analysis_directories'] = [str(analysis)]
    st.session_state['analysis_comparison_view'] = (str(analysis), 'id')
    st.session_state['analysis_species_multi'] = ['OH']
    st.session_state['figure_columns'] = 2
    st.session_state['score_text'] = 'weights: {}\n'
    def loader(*args, **kwargs):
        st.session_state['figure_columns'] = 3
        st.session_state['score_text'] = 'source weights'
        for key in ('analysis_directory', 'analysis_directories', 'analysis_comparison_view'):
            st.session_state.pop(key, None)
        return ('loaded',)
    with patch.object(ui_loading, 'load_results_into_session', side_effect=loader):
        ui_loading.load_restored_results_into_session(source)
    st.write('done')


def test_restore_loader_preserves_pending_analysis_and_figure_controls(tmp_path):
    source = tmp_path / 'new'; source.mkdir()
    session = tmp_path / 'session'; session.mkdir()
    analysis = session / 'analysis'; analysis.mkdir()
    app = AppTest.from_function(_app, args=(str(tmp_path), str(source), str(analysis)),
                                default_timeout=30).run()
    assert not app.exception
    assert app.session_state['analysis_directory'] == str(analysis)
    assert app.session_state['analysis_directories'] == [str(analysis)]
    assert app.session_state['analysis_comparison_view'][0] == str(analysis)
    assert app.session_state['analysis_species_multi'] == ['OH']
    assert app.session_state['figure_columns'] == 2
    assert app.session_state['score_text'] == 'weights: {}\n'


def test_restore_loader_drops_missing_analysis_directory(tmp_path):
    source = tmp_path / 'new'; source.mkdir()
    missing = tmp_path / 'missing'
    app = AppTest.from_function(_app, args=(str(tmp_path), str(source), str(missing)),
                                default_timeout=30).run()
    assert not app.exception
    assert 'analysis_directory' not in app.session_state
    assert 'analysis_directories' not in app.session_state
    assert 'analysis_comparison_view' not in app.session_state
