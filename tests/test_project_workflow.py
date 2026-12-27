"""The visible save/update workflow, including provenance and scope safety."""
import json
from pathlib import Path

import yaml
from streamlit.testing.v1 import AppTest


def workflow_app(root):
    from pathlib import Path
    import streamlit as st
    from pyteck.respecth.project_storage import new_session
    from pyteck.respecth.ui_projects import render_project_controls
    from pyteck.respecth.ui_state import restore_session_into_streamlit, persist_session_from_streamlit
    root = Path(root)
    st.session_state.setdefault('workspace_root', str(root))
    restore_session_into_streamlit(root)
    if not st.session_state.get('session_workspace'):
        st.session_state['session_workspace'] = str(new_session(root))
    st.session_state.setdefault('project_controls', True)
    st.text_area('任务草稿', key='config_text')
    render_project_controls(root)
    persist_session_from_streamlit(root)


def test_visible_save_update_and_refresh(tmp_path):
    app = AppTest.from_function(workflow_app, args=(str(tmp_path),), default_timeout=30).run()
    app.text_area(key='config_text').set_value('workers: 1\n').run()
    app.text_input(key='project_save_name').set_value('甲胺研究').run()
    app.button(key='project_save').click().run()
    assert not app.exception, [e.message for e in app.exception]
    project = Path(app.session_state['active_project_directory'])
    app.text_area(key='config_text').set_value('workers: 2\n').run()
    app.button(key='project_save').click().run()
    assert not app.exception, [e.message for e in app.exception]
    assert app.session_state['active_project_revision_id'] == 'r000002'
    assert not (project / 'revisions/r000001').exists()
    session_id = Path(app.session_state['session_workspace']).name
    # Simulate a fresh WebSocket with the same URL and no old connected editor.
    for lease in (tmp_path / '.pyteck/state/viewers').glob('*.json'):
        data = json.loads(lease.read_text(encoding='utf-8'))
        data['updated_utc'] = '2000-01-01T00:00:00+00:00'
        lease.write_text(json.dumps(data), encoding='utf-8')
    refreshed = AppTest.from_function(workflow_app, args=(str(tmp_path),), default_timeout=30)
    refreshed.query_params['pyteck_session'] = session_id
    refreshed.run()
    assert not refreshed.exception
    assert yaml.safe_load(refreshed.session_state['config_text']) == {'workers': 2}
    assert refreshed.session_state['active_project_revision_id'] == 'r000002'



def test_browsed_history_is_not_silently_saved(tmp_path):
    from pyteck.respecth.project_actions import save_current_project
    history = tmp_path / 'history'
    history.mkdir()
    (history / 'manifest.json').write_text('{"status":"completed"}', encoding='utf-8')
    state = {'config_text': 'workers: 3', 'loaded_output': str(history)}
    revision = save_current_project(tmp_path, state, name='仅草稿')
    assert not (revision / 'runs').exists()
    assert yaml.safe_load((revision / 'draft.yaml').read_text(encoding='utf-8')) == {'workers': 3}


def test_registered_calculation_saved_without_loading_and_preserves_old_runs(tmp_path):
    from pyteck.respecth.project_actions import save_current_project, prepare_latest_result_save
    from pyteck.respecth.project_storage import new_session
    session = new_session(tmp_path)
    first = session / 'runs/main'
    second = session / 'runs/new-run'
    for run, prediction in ((first, 1), (second, 2)):
        run.mkdir(parents=True)
        (run / 'cache').mkdir()
        history = run / 'cache/case.h5'
        history.write_bytes(bytes([prediction]))
        (run / 'manifest.json').write_text(json.dumps({
            'status': 'completed', 'config': {'label': run.name},
            'cases': [], 'results': [{'case_id': 'point', 'history_path': str(history),
                                      'predictions': {'OH': prediction}}]}), encoding='utf-8')
    state = {'session_workspace': str(session), 'output': str(first),
             'config_text': 'workers: 1'}
    prepare_latest_result_save(state)
    one = save_current_project(tmp_path, state, name='自动包含结果')
    state.update(output=str(second), project_include_results=False, project_draft_only=True)
    prepare_latest_result_save(state)
    assert state['project_working_set']['pending_run'] == str(second)
    two = save_current_project(tmp_path, state)
    archived = {p.name: p for p in (two / 'runs').iterdir()}
    assert len(archived) == 2
    added = next(p for key, p in archived.items() if key != 'main')
    main = archived['main']
    old_data = json.loads((main / 'manifest.json').read_text(encoding='utf-8'))
    new_data = json.loads((added / 'manifest.json').read_text(encoding='utf-8'))
    assert old_data['results'][0]['predictions']['OH'] == 1
    assert new_data['results'][0]['predictions']['OH'] == 2
    assert (main / 'cache/case.h5').read_bytes() == b'\x01'
    assert (added / 'cache/case.h5').read_bytes() == b'\x02'
    assert not one.exists()


def test_new_run_scope_defaults_apply_in_project_ui_without_loading_results(tmp_path):
    from pyteck.respecth.project_storage import new_session
    session = new_session(tmp_path)
    output = session / 'runs/main'
    output.mkdir(parents=True)
    (output / 'manifest.json').write_text(json.dumps({
        'status': 'completed', 'config': {}, 'cases': [], 'results': []}), encoding='utf-8')
    app = AppTest.from_function(workflow_app, args=(str(tmp_path),), default_timeout=30)
    initial = dict(session_workspace=str(session), output=str(output),
                   config_text='workers: 1', project_draft_only=True,
                   project_include_results=False, project_save_scope=True)
    for key, value in initial.items():
        app.session_state[key] = value
    app.run()
    app.text_input(key='project_save_name').set_value('默认保存模拟').run()
    attachments = app.multiselect(key='project_add_attachments')
    attachment = next(value for value in attachments.options if value.startswith('runs/'))
    attachments.select(attachment).run()
    app.button(key='project_save').click().run()
    assert not app.exception, [item.message for item in app.exception]
    assert not app.error, [item.value for item in app.error]
    revision = Path(app.session_state['active_project_directory']) / 'revisions/r000001'
    assert (revision / attachment / 'manifest.json').is_file()


def test_completed_run_on_another_page_requests_loading_latest_result(tmp_path):
    output = tmp_path / 'run'
    output.mkdir()
    (output / 'progress.json').write_text(json.dumps({
        'status': 'completed', 'completed_cases': 2, 'total_cases': 2}), encoding='utf-8')
    # Keep the startup marker stable across the full-app rerun.
    def app_body(output):
        import streamlit as st
        from pyteck.respecth.ui_result_library import render_global_context
        if 'initialized' not in st.session_state:
            st.session_state.update(initialized=True, output=output, auto_load_run_output=output)
        render_global_context()
    app = AppTest.from_function(app_body, args=(str(output),), default_timeout=30).run()
    assert not app.exception, [item.message for item in app.exception]
    assert app.session_state['pending_result_output'] == str(output)
    assert 'auto_load_run_output' not in app.session_state


def test_default_project_panel_has_only_three_actions(tmp_path):
    app = AppTest.from_function(workflow_app, args=(str(tmp_path),), default_timeout=30).run()
    assert not app.exception
    assert [button.label for button in app.button] == ['保存', '加载', '清除']
    assert not app.checkbox and not app.multiselect
