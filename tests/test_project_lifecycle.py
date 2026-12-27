"""Automatic cleanup removes unsaved numerical files, retaining live work."""
from pathlib import Path
import json
from pyteck.respecth.project_lifecycle import cleanup_idle_sessions, clear_current_project
from pyteck.respecth.project_storage import new_session
from pyteck.respecth.project_repository import save_revision
from pyteck.respecth.ui_state import touch_viewer_lease


def test_startup_removes_idle_results_but_keeps_current_live_and_saved(tmp_path):
    idle, current, live = [new_session(tmp_path) for _ in range(3)]
    for session in (idle,current,live):
        (session/'runs').mkdir()
        (session/'runs/result.bin').write_bytes(b'numerical data')
    saved = save_revision(tmp_path,'published',config={})
    touch_viewer_lease(tmp_path,'another-tab',session_id=live.name)
    report = cleanup_idle_sessions(tmp_path,current_session=current,viewer_id='this-tab')
    assert str(idle) in report['deleted']
    assert not idle.exists()
    assert current.exists() and live.exists() and saved.exists()
    assert any(row['path']==str(live) for row in report['skipped'])


def test_clear_skips_running_task_without_changing_state(tmp_path):
    from types import SimpleNamespace
    import pytest
    session = new_session(tmp_path)
    state = {'session_workspace':str(session),'worker':SimpleNamespace(is_alive=lambda:True)}
    with pytest.raises(ValueError,match='运行'):
        clear_current_project(tmp_path,state)
    assert session.exists() and state['session_workspace']==str(session)


def startup_app(root):
    import os
    from unittest.mock import patch
    import streamlit as st
    from pyteck.respecth.app import main
    st.session_state['workspace_root'] = root
    with patch.dict(os.environ, PYTECK_WORKSPACE=root):
        main()


def test_gui_startup_offers_session_before_cleanup(tmp_path):
    from streamlit.testing.v1 import AppTest
    idle = new_session(tmp_path)
    (idle/'unsaved-result.bin').write_bytes(b'unsaved calculation')
    app = AppTest.from_function(startup_app,args=(str(tmp_path),),default_timeout=60).run()
    assert not app.exception
    labels = {panel.label for panel in app.expander}
    assert '打开成果' not in labels and '清理与维护' not in labels
    assert idle.exists()
    app.radio(key='workspace_start_action').set_value('临时会话与清理').run()
    app.button(key='startup_discard').click().run()
    assert not idle.exists()
    app.radio(key='workspace_start_action').set_value('新建项目').run()
    app.button(key='startup_new').click().run()
    assert Path(app.session_state['session_workspace']).is_dir()
    assert [b.label for b in app.button if b.key in {'project_save','project_load','project_clear'}] == ['保存','加载','清除']


def test_clear_also_releases_memory_and_reproducible_cache(tmp_path, monkeypatch):
    from pyteck.respecth import cache_maintenance
    session = new_session(tmp_path)
    archive = tmp_path / '.pyteck/cache/downloads/results.zip'
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b'download copy')
    saved = save_revision(tmp_path, 'saved', config={})
    state = {'session_workspace': str(session), 'loaded_run': object(),
             'config_text': 'workers: 1'}
    monkeypatch.setattr(cache_maintenance, 'busy_reasons', lambda root: [])
    report = clear_current_project(tmp_path, state)
    assert not session.exists() and not archive.exists()
    assert 'loaded_run' not in state
    assert saved.exists()
    assert report['cache']['deleted'] == 1


def test_cleanup_retries_frozen_dependency_after_idle_owner_is_deleted(tmp_path):
    dependency, owner, current = [new_session(tmp_path) for _ in range(3)]
    frozen = dependency / 'views/r000001/dependencies/experiment.xml'
    frozen.parent.mkdir(parents=True)
    frozen.write_text('<experiment/>')
    (owner / 'job.json').write_text(json.dumps({'path': str(frozen)}))
    report = cleanup_idle_sessions(tmp_path, current_session=current,
                                    selected=[str(dependency), str(owner)])
    assert set(report['deleted']) == {str(dependency), str(owner)}
    assert not report['skipped'] and not report['errors']
    assert not frozen.exists() and current.exists()


def test_clear_removes_frozen_inputs_and_released_dependencies(tmp_path):
    from pyteck.respecth.ui_state import persist_session_state
    dependency, current = [new_session(tmp_path) for _ in range(2)]
    frozen = dependency / 'views/r000001/dependencies/experiment.xml'
    frozen.parent.mkdir(parents=True)
    frozen.write_text('<experiment/>')
    saved = save_revision(tmp_path, 'keep', config={})
    state = {'session_workspace': str(current), 'viewer_id': 'closing-view',
             'project_working_set': {'runs': [str(frozen.parent)]}}
    persist_session_state(tmp_path, state, expected_revision=0)
    report = clear_current_project(tmp_path, state)
    assert not current.exists() and frozen.exists()
    assert saved.exists() and Path(state['session_workspace']).exists()
    assert set(report['deleted']) == {str(current)}


def test_cleanup_preserves_live_owner_and_its_frozen_inputs(tmp_path):
    dependency, live, idle = [new_session(tmp_path) for _ in range(3)]
    frozen = dependency / 'views/revision/dependencies/input.xml'
    frozen.parent.mkdir(parents=True)
    frozen.write_text('<experiment/>')
    (live / 'job.json').write_text(json.dumps({'path': str(frozen)}))
    touch_viewer_lease(tmp_path, 'live-view', session_id=live.name)
    report = cleanup_idle_sessions(tmp_path, viewer_id='other-view',
                                    selected=list(map(str, [dependency, live, idle])))
    assert report['deleted'] == [str(idle)]
    assert frozen.exists() and live.exists()
    assert {item['path'] for item in report['skipped']} == {str(dependency), str(live)}
