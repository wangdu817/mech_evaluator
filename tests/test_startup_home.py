import json
from pathlib import Path

from streamlit.testing.v1 import AppTest


def home_app():
    import streamlit as st
    from pyteck.respecth.ui_workspace import select_workspace
    from pyteck.respecth.ui_startup import render_workspace_home
    from pyteck.respecth.ui_state import restore_session_into_streamlit, persist_session_from_streamlit
    from pyteck.respecth.project_storage import new_session
    from pyteck.respecth.ui_projects import render_project_controls
    root = select_workspace()
    render_workspace_home(root)
    restore_session_into_streamlit(root)
    if not st.session_state.get('session_workspace'):
        st.session_state['session_workspace'] = str(new_session(root))
    render_project_controls(root)
    st.write('ready')
    persist_session_from_streamlit(root)


def select_directory(app, root):
    app.text_input(key='workspace_path_input').set_value(str(root)).run()
    app.button(key='select_workspace').click().run()
    assert not app.exception


def test_directory_then_explicit_new_even_when_url_points_to_old_session(tmp_path, monkeypatch):
    from pyteck.respecth.ui_workspace import initialize_workspace
    from pyteck.respecth.project_storage import new_session
    from pyteck.respecth.ui_state import persist_session_state
    monkeypatch.delenv('PYTECK_WORKSPACE', raising=False)
    root = initialize_workspace(str(tmp_path/'work'))
    old = new_session(root)
    persist_session_state(root, {'workspace_root':str(root), 'session_workspace':str(old),
        'viewer_id':'old-view', 'config_text':'workers: 3'}, expected_revision=0)
    lease = root/'.pyteck/state/viewers/old-view.json'
    data = json.loads(lease.read_text()); data['updated_utc'] = '2000-01-01T00:00:00+00:00'
    lease.write_text(json.dumps(data))
    app = AppTest.from_function(home_app, default_timeout=30)
    app.query_params['pyteck_session'] = old.name
    app.run()
    assert not app.exception
    assert 'workspace_root' not in app.session_state
    assert 'session_workspace' not in app.session_state
    select_directory(app, root)
    assert 'session_workspace' not in app.session_state
    assert app.radio(key='workspace_start_action').value == '新建项目'
    app.button(key='startup_new').click().run()
    assert not app.exception
    assert app.session_state['session_workspace'] != str(old)
    assert old.exists()
    assert any('当前项目：未命名项目（未保存）' in item.value for item in app.caption)
    # A separate opening must again start at directory selection.
    fresh = AppTest.from_function(home_app, default_timeout=30).run()
    assert 'session_workspace' not in fresh.session_state
    assert fresh.button(key='select_workspace')


def test_load_project_from_home_shows_current_name(tmp_path, monkeypatch):
    from pyteck.respecth.project_repository import save_revision
    monkeypatch.delenv('PYTECK_WORKSPACE', raising=False)
    root = tmp_path/'work'; root.mkdir()
    save_revision(root, '甲胺研究', config={'workers':2})
    app = AppTest.from_function(home_app, default_timeout=30).run()
    select_directory(app, root)
    app.radio(key='workspace_start_action').set_value('加载项目').run()
    app.button(key='startup_open_project').click().run()
    assert not app.exception, [item.message for item in app.exception]
    assert not app.error, [item.value for item in app.error]
    assert app.session_state['active_project_name'] == '甲胺研究'
    assert any('当前项目：甲胺研究' == item.value for item in app.caption)
    assert any('项目已加载：甲胺研究' in item.value for item in app.success)


def test_home_restores_selected_idle_session(tmp_path, monkeypatch):
    from pyteck.respecth.project_storage import new_session
    monkeypatch.delenv('PYTECK_WORKSPACE', raising=False)
    root = tmp_path/'work'; root.mkdir()
    old = new_session(root)
    (old/'saved.bin').write_bytes(b'data')
    app = AppTest.from_function(home_app, default_timeout=30).run()
    select_directory(app, root)
    app.radio(key='workspace_start_action').set_value('临时会话与清理').run()
    app.button(key='startup_restore').click().run()
    assert not app.exception
    assert app.session_state['session_workspace'] == str(old)
    assert (old/'saved.bin').read_bytes() == b'data'


def test_home_batch_cleanup_retains_saved_project(tmp_path, monkeypatch):
    from pyteck.respecth.project_storage import new_session
    from pyteck.respecth.project_repository import save_revision
    monkeypatch.delenv('PYTECK_WORKSPACE', raising=False)
    root = tmp_path/'work'; root.mkdir()
    project = save_revision(root, '保留项目', config={})
    original = (project/'revision.json').read_bytes()
    sessions = [new_session(root), new_session(root)]
    app = AppTest.from_function(home_app, default_timeout=30).run()
    select_directory(app, root)
    app.radio(key='workspace_start_action').set_value('临时会话与清理').run()
    app.multiselect(key='startup_cleanup_sessions').set_value(list(map(str, sessions))).run()
    app.button(key='startup_cleanup').click().run()
    assert not app.exception, [item.message for item in app.exception]
    assert not any(session.exists() for session in sessions)
    assert (project/'revision.json').read_bytes() == original
    assert any('已清理 2 个' in item.value for item in app.success)


def test_reselecting_directory_drops_the_previous_startup_context(tmp_path, monkeypatch):
    monkeypatch.delenv('PYTECK_WORKSPACE', raising=False)
    app = AppTest.from_function(home_app, default_timeout=30).run()
    select_directory(app, tmp_path/'first')
    app.button(key='startup_change_workspace').click().run()
    assert 'workspace_root' not in app.session_state
    select_directory(app, tmp_path/'second')
    app.button(key='startup_new').click().run()
    assert not app.exception
    assert Path(app.session_state['session_workspace']).is_relative_to(tmp_path/'second')
