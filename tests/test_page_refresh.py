import json
import os
from pathlib import Path
import threading

import pytest

from pyteck.respecth.project_storage import new_session
from pyteck.respecth.ui_refresh import restore_tab_context
from pyteck.respecth.ui_state import persist_session_state, state_path


def saved_tab(root):
    session = new_session(root)
    output = session/'runs/main'; output.mkdir(parents=True)
    state = {'workspace_root':str(root), 'session_workspace':str(session),
             'output':str(output), 'main_page':'run', 'viewer_id':'previous-tab',
             'active_project_name':'当前研究', 'config_text':'workers: 1\n'}
    persist_session_state(root, state, expected_revision=0)
    (root/'.pyteck/state/viewers/previous-tab.json').unlink()
    context = {'navigation':'reload', 'stored':{'workspace':str(root), 'session_id':session.name}}
    return session, output, state, context


def test_refresh_resumes_same_running_writer_without_restarting(tmp_path):
    session, output, original, context = saved_tab(tmp_path)
    stop = threading.Event()
    worker = threading.Thread(target=lambda:stop.wait(30),daemon=True)
    worker.start()
    lock = output/'run.lock'
    lock.write_text(json.dumps({'pid':os.getpid(),'thread':worker.ident}))
    before = lock.read_bytes()
    try:
        state = {}
        assert restore_tab_context(state, context, tmp_path, session.name)
        assert state['worker'] is worker and worker.is_alive()
        assert state['output'] == str(output)
        assert state['main_page'] == 'run'
        assert state['active_project_name'] == '当前研究'
        assert state['workspace_home_done'] and state['startup_restored']
        assert '正在运行' in state['page_resume_notice']
        assert lock.read_bytes() == before and not (output/'CANCEL').exists()
        assert len(list((tmp_path/'sessions').iterdir())) == 1
    finally:
        stop.set(); worker.join(3)


@pytest.mark.parametrize('change', ['new_navigation', 'missing_tab', 'different_session', 'different_workspace', 'no_server_workspace'])
def test_new_opening_and_mismatched_tab_do_not_auto_restore(tmp_path, change):
    session, _, _, context = saved_tab(tmp_path)
    root = tmp_path
    if change == 'new_navigation': context['navigation'] = 'navigate'
    elif change == 'missing_tab': context['stored'] = None
    elif change == 'different_session': context['stored']['session_id'] = 'other'
    elif change == 'different_workspace': context['stored']['workspace'] = str(tmp_path/'other')
    else: root = None
    state = {'keep':'unchanged'}
    assert not restore_tab_context(state, context, root, session.name)
    assert state == {'keep':'unchanged'}


def test_missing_or_corrupt_session_falls_back_without_overwriting(tmp_path):
    session, _, _, context = saved_tab(tmp_path)
    path = state_path(tmp_path, session.name)
    path.write_text('broken json')
    state = {}
    assert not restore_tab_context(state, context, tmp_path, session.name)
    assert state == {} and path.read_text() == 'broken json'
    path.unlink()
    assert not restore_tab_context(state, context, tmp_path, session.name)


def test_reload_hint_does_not_override_another_live_tab(tmp_path):
    from pyteck.respecth.ui_state import touch_viewer_lease, read_only_guard
    session, _, _, context = saved_tab(tmp_path)
    touch_viewer_lease(tmp_path, 'another-live-tab', session_id=session.name)
    state = {}
    before = state_path(tmp_path, session.name).read_bytes()
    assert restore_tab_context(state, context, tmp_path, session.name)
    assert state['session_writer_conflict'] and read_only_guard(tmp_path, state)
    assert state_path(tmp_path, session.name).read_bytes() == before


def test_refresh_state_excludes_readonly_download_and_action_widgets(tmp_path):
    from pyteck.respecth.ui_state import durable_state, restore_durable_state
    state = {'figure_columns':2, 'figure_xy_composite_abc':False, 'analysis_start':True,
             'analysis_cases_table':{'edited_rows':{}}}
    payload = durable_state(state)
    assert payload['state'] == {'figure_columns':2}
    payload['state'].update(figure_xy_legacy=False, analysis_start=False, analysis_cases_table={})
    restored = restore_durable_state(payload, workspace_root=tmp_path)
    assert restored['figure_columns'] == 2
    assert 'figure_xy_legacy' not in restored and 'analysis_start' not in restored
    assert 'analysis_cases_table' not in restored


def lazy_results_app(root, session):
    from pathlib import Path
    from unittest.mock import patch
    import streamlit as st
    import yaml
    from pyteck.respecth import app, ui_loading
    if not st.session_state.get('lazy_fixture_ready'):
        st.session_state.update(workspace_root=root, session_workspace=session,
            workspace_home_done=True, main_page='run', loaded_output=str(Path(session)/'old-results'),
            config_text=yaml.safe_dump({'datasets':[], 'mechanisms':[], 'output':str(Path(session)/'runs/main')}),
            lazy_fixture_ready=True, lazy_load_calls=0)
    def load(*args, **kwargs):
        st.session_state['lazy_load_calls'] += 1
    with patch.object(ui_loading, 'load_restored_results_into_session', side_effect=load), \
         patch.object(app, '_progress_panel'):
        app.main()


def test_run_page_does_not_load_previous_results_until_opening_results(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv('PYTECK_WORKSPACE',str(tmp_path))
    session = new_session(tmp_path)
    app = AppTest.from_function(lazy_results_app,args=(str(tmp_path),str(session)),default_timeout=30).run()
    assert not app.exception
    assert app.session_state['lazy_load_calls'] == 0
    app.radio(key='main_page').set_value('results').run()
    assert not app.exception
    assert app.session_state['lazy_load_calls'] == 1
