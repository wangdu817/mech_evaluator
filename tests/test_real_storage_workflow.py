"""Real Cantera + Streamlit AppTest integration (not a browser test).

All inputs are copied and every numerical/project/recovery artifact is confined
to the pytest workspace. Solvers and storage services are not mocked.
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml
from streamlit.testing.v1 import AppTest


@pytest.mark.parametrize('command', ['score', 'redraw'])
def test_cli_postprocessing_preserves_revision(computed_workspace, command, monkeypatch):
    from pyteck.respecth.cli import main
    from pyteck.respecth.project_repository import save_revision, project_for_revision, open_revision

    root, session, output, config = computed_workspace
    revision = save_revision(root, 'CLI成果', run_output=output, config=config)
    before = {str(p.relative_to(revision)): p.read_bytes()
              for p in revision.rglob('*') if p.is_file()}
    from pyteck.respecth import workspace_identity
    from pyteck.respecth.workspace_service import WorkspaceService

    # Keep the archived v2 paths short. The fixture directory supplies its
    # own isolated local discovery parent for this migration test.
    monkeypatch.setattr(workspace_identity, "active_workspace_parent", lambda: root.parent)
    with WorkspaceService(root):
        assert main([command, str(revision / 'runs/main')]) == 0
    assert open_revision(project_for_revision(revision)) == revision
    assert before == {str(p.relative_to(revision)): p.read_bytes()
                      for p in revision.rglob('*') if p.is_file()}


@pytest.fixture
def computed_workspace(tmp_path, monkeypatch):
    from pyteck.respecth.project_storage import new_session

    from pyteck.respecth.workspace_identity import _private_directory

    root = _private_directory(tmp_path / "p") / "w"
    root.mkdir()
    monkeypatch.setenv('PYTECK_WORKSPACE', str(root))
    inputs = root / 'inputs'; inputs.mkdir()
    repository = Path(__file__).resolve().parents[1]
    xml = inputs / 'jsr.xml'
    mechanism = inputs / 'h2o2.yaml'
    shutil.copy2(repository / 'examples/respecth/synthetic-jsr.xml', xml)
    shutil.copy2(repository / 'examples/respecth/mechanisms/h2o2.yaml', mechanism)
    session = new_session(root)
    output = session / 'runs/main'
    config = {'schema_version': 1, 'datasets': [str(xml)],
              'mechanisms': [{'id': 'h2o2', 'path': str(mechanism)}],
              'output': str(output), 'workers': 1,
              'solver': {'verify': True}, 'grid': {'enabled': False},
              'figure': {}, 'scoring': {}}
    # Seed v2 in a separate process before binding. The old repository and
    # Streamlit fixtures below exercise legacy import and UI compatibility.
    config_file = root / 'run.yaml'
    config_file.write_text(yaml.safe_dump(config), encoding='utf-8')
    legacy = ("from pyteck.respecth.runner import load_config, run_project; import sys; "
              "run_project(load_config(sys.argv[1]))")
    completed = subprocess.run([sys.executable, '-B', '-c', legacy, str(config_file)], cwd=repository,
                               capture_output=True, text=True, timeout=120)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    memory_stop = manifest.get('execution', {}).get('memory_stop_reason')
    if memory_stop:
        pytest.skip(memory_stop)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    successes = [row for row in manifest['results']
                 if row['status'] == 'success' and row['validation'].get('passed') is True]
    assert len(successes) == 2, [(row['status'], row.get('reason')) for row in manifest['results']]
    assert all(Path(row['history_path']).is_file() for row in successes)
    return root, session, output, config


def storage_app(root, session, output, config, load_at_start=True):
    from pathlib import Path
    import streamlit as st
    import yaml
    from pyteck.respecth.ui_loading import load_results_into_session
    from pyteck.respecth.ui_projects import render_project_controls
    from pyteck.respecth.ui_state import persist_session_from_streamlit

    if not st.session_state.get('real_workflow_initialized'):
        st.session_state.update(workspace_root=root, session_workspace=session,
            output=output, config_text=yaml.safe_dump(config, allow_unicode=True),
            project_controls=True, project_more=True, real_workflow_initialized=True)
        if load_at_start:
            load_results_into_session(output)
    st.text_area('任务草稿', key='config_text')
    render_project_controls(Path(root))
    persist_session_from_streamlit(Path(root))


def test_real_jsr_saved_without_loading_and_project_opens_results(computed_workspace):
    root, session, output, config = computed_workspace
    app = AppTest.from_function(storage_app,
        args=(str(root), str(session), str(output), config, False), default_timeout=60).run()
    assert not app.exception
    assert 'loaded_run' not in app.session_state
    app.text_input(key='project_save_name').set_value('直接保存计算结果').run()
    attachments = app.multiselect(key='project_add_attachments')
    attachment = next(value for value in attachments.options if value.startswith('runs/'))
    attachments.select(attachment).run()
    app.button(key='project_save').click().run()
    assert not app.exception, [item.message for item in app.exception]
    assert not app.error, [item.value for item in app.error]
    project = Path(app.session_state['active_project_directory'])
    assert (project / 'revisions/r000001' / attachment / 'manifest.json').is_file()
    app.button(key='project_load').click().run()
    if any(widget.key == 'project_load_switch' for widget in app.selectbox):
        app.selectbox(key='project_load_switch').set_value('清除未保存内容后切换').run()
    app.button(key='project_load_confirm').click().run()
    assert not app.exception, [item.message for item in app.exception]
    assert not app.error, [item.value for item in app.error]
    results = app.session_state['loaded_run'][3]
    assert len(results) == 2
    assert all(row.status == 'success' and Path(row.history_path).is_file() for row in results)


def test_real_jsr_ui_save_update_and_load_cleans_unsaved_draft(computed_workspace):
    root, session, output, config = computed_workspace
    app = AppTest.from_function(storage_app,
        args=(str(root), str(session), str(output), config), default_timeout=60).run()
    assert not app.exception, [item.message for item in app.exception]
    assert len(app.session_state['loaded_run'][3]) == 2
    app.text_input(key='project_save_name').set_value('真实JSR保存流程').run()
    attachments = app.multiselect(key='project_add_attachments')
    attachment = next(value for value in attachments.options if value.startswith('runs/'))
    attachments.select(attachment).run()
    app.button(key='project_save').click().run()
    assert not app.exception, [item.message for item in app.exception]
    assert not app.error, [item.value for item in app.error]
    project = Path(app.session_state['active_project_directory'])
    first = project / 'revisions/r000001'
    changed = {**config, 'workers': 2}
    app.text_area(key='config_text').set_value(yaml.safe_dump(changed)).run()
    app.button(key='project_save').click().run()
    assert not app.exception, [item.message for item in app.exception]
    assert not app.error, [item.value for item in app.error]
    assert app.session_state['active_project_revision_id'] == 'r000002'
    assert not first.exists()

    # Loading the saved project drops an uncommitted third draft and its workspace.
    pending = {**config, 'workers': 3}
    app.text_area(key='config_text').set_value(yaml.safe_dump(pending)).run()
    old_session = app.session_state['session_workspace']
    app.button(key='project_load').click().run()
    app.selectbox(key='project_load_switch').set_value('清除未保存内容后切换').run()
    app.button(key='project_load_confirm').click().run()
    assert not app.exception and not app.error
    assert yaml.safe_load(app.session_state['config_text'])['workers'] == 2
    assert app.session_state['active_project_revision_id'] == 'r000002'
    assert not Path(old_session).exists()
    assert len(app.session_state['loaded_run'][3]) == 2
    assert not first.exists()



def test_real_result_service_recovery_cache_cleanup_and_saved_project_reopen(computed_workspace):
    from pyteck.respecth.cache_maintenance import cleanup
    from pyteck.respecth.project_actions import save_current_project
    from pyteck.respecth.project_repository import open_revision, materialize_revision
    from pyteck.respecth.runner import load_run
    from pyteck.respecth.session_maintenance import delete_sessions, session_preview
    from pyteck.respecth.ui_state import persist_session_state, restore_session_state

    root, session, output, config = computed_workspace
    manifest, experiments, cases, results = load_run(output)
    state = {'workspace_root': str(root), 'session_workspace': str(session),
             'output': str(output), 'loaded_output': str(output),
             'loaded_run': (manifest, experiments, cases, results),
             'config_text': yaml.safe_dump(config), 'viewer_id': 'service-view',
             'analysis_species_multi': ['H2O'], 'figure_columns': 2}
    revision = save_current_project(root, state, name='真实成果恢复链路')
    histories = {Path(result.history_path): Path(result.history_path).read_bytes() for result in results}
    persist_session_state(root, state, expected_revision=0)
    restored = {}
    restore_session_state(root, restored, session_id=session.name)
    assert restored['analysis_species_multi'] == ['H2O']
    assert restored['figure_columns'] == 2
    assert restored['active_project_revision_id'] == 'r000001'

    cache = root / '.pyteck/cache/downloads/results.zip'
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b'regenerable download copy')
    cleanup_report = cleanup(root, ['archives'])
    assert not cleanup_report['blocked'], cleanup_report['blocked']
    assert cleanup_report['deleted'] == 1 and not cache.exists()
    assert all(path.read_bytes() == original for path, original in histories.items())

    # Simulate an idle/disconnected browser: remove only this test view lease.
    (root / '.pyteck/state/viewers/service-view.json').unlink()
    preview = session_preview(root, [str(session)])
    assert not preview['blocked'], preview['blocked']
    report = delete_sessions(root, [str(session)], confirmed=True)
    assert report['deleted'] == [str(session)]
    assert not session.exists()
    assert all(not path.exists() for path in histories)
    # The saved project remains independently readable while its source is gone.
    project = Path(state['active_project_directory'])
    view = materialize_revision(open_revision(project), root / 'isolated-view')
    saved_run = next((view / 'runs').iterdir())
    saved_results = load_run(saved_run)[3]
    assert len(saved_results) == 2
    assert {row.case_id: row.predictions for row in saved_results} == {
        row.case_id: row.predictions for row in results}
