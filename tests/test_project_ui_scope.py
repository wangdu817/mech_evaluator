"""Project actions expose a single bundled save and explicit session ending."""
from pathlib import Path
import json
from streamlit.testing.v1 import AppTest
from pyteck.respecth.project_repository import save_revision


def project_controls_app(root):
    import streamlit as st
    from pathlib import Path
    from pyteck.respecth.project_storage import new_session
    from pyteck.respecth.ui_projects import render_project_controls
    st.session_state.setdefault('session_workspace', str(new_session(root))) if 'session_workspace' not in st.session_state else None
    st.session_state.setdefault('config_text', 'workers: 1')
    render_project_controls(Path(root))


def test_default_actions_and_load_are_project_only(tmp_path):
    revision = save_revision(tmp_path, '研究项目', config={'workers': 3})
    app = AppTest.from_function(project_controls_app, args=(str(tmp_path),), default_timeout=30).run()
    assert not app.exception
    assert [b.label for b in app.button] == ['保存', '加载', '清除']
    outgoing = Path(app.session_state['session_workspace'])
    app.button(key='project_load').click().run()
    app.selectbox(key='project_load_switch').select('清除未保存内容后切换').run()
    app.button(key='project_load_confirm').click().run()
    assert not app.exception and not app.error
    assert app.session_state['active_project_directory'] == str(revision.parent.parent)
    assert 'workers: 3' in app.session_state['config_text']
    session = Path(app.session_state['session_workspace'])
    assert json.loads((session/'session.json').read_text())['project_id'] == revision.parent.parent.name
    assert not outgoing.exists()


def test_clear_keeps_saved_project_and_drops_temporary_results(tmp_path):
    app = AppTest.from_function(project_controls_app, args=(str(tmp_path),), default_timeout=30).run()
    app.text_input(key='project_save_name').set_value('保留项目').run()
    app.button(key='project_save').click().run()
    assert not app.exception and not app.error
    project = Path(app.session_state['active_project_directory'])
    session = Path(app.session_state['session_workspace'])
    (session/'unsaved.bin').write_bytes(b'unsaved')
    app.button(key='project_clear').click().run()
    assert session.exists()
    app.button(key='project_clear_confirm').click().run()
    assert not app.exception and not app.error
    assert (project/'project.json').exists()
    assert not session.exists()
    assert 'active_project_directory' not in app.session_state
    assert Path(app.session_state['session_workspace']).exists()


def test_save_ignores_legacy_partial_scope_preferences(tmp_path):
    from pyteck.respecth.project_storage import new_session
    session = new_session(tmp_path)
    run = session/'runs/main'
    run.mkdir(parents=True)
    (run/'manifest.json').write_text(json.dumps({'status':'completed','config':{},'cases':[],'results':[]}),encoding='utf-8')
    app = AppTest.from_function(project_controls_app,args=(str(tmp_path),),default_timeout=30)
    for key,value in dict(session_workspace=str(session), output=str(run), latest_project_run=str(run),
        project_draft_only=True, project_include_results=False,
        project_working_set={'runs': [], 'excluded_components':['runs','figures']}).items():
        app.session_state[key] = value
    app.run()
    app.text_input(key='project_save_name').set_value('包含结果').run()
    attachments = app.multiselect(key='project_add_attachments')
    attachment = next(value for value in attachments.options if value.startswith('runs/'))
    attachments.select(attachment).run()
    app.button(key='project_save').click().run()
    assert not app.exception and not app.error
    project = Path(app.session_state['active_project_directory'])
    assert (project/'revisions/r000001'/attachment/'manifest.json').exists()
