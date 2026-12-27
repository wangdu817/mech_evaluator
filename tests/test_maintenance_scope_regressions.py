import json
from unittest.mock import patch

from pyteck.respecth import project_storage as storage
from pyteck.respecth.session_maintenance import delete_sessions, session_preview


def _session(root):
    path = storage.new_session(root)
    (path / 'simulation').mkdir()
    (path / 'simulation' / 'manifest.json').write_text('{}', encoding='utf-8')
    return path


def test_unrelated_running_view_does_not_block_idle_session_delete(tmp_path):
    selected = _session(tmp_path)
    current = _session(tmp_path)
    class Worker:
        def is_alive(self): return True
    state = {'session_workspace': str(current), 'output': str(current / 'simulation'),
             'worker': Worker(), 'config_text': 'workers: 1'}
    with patch('pyteck.respecth.session_maintenance._active_analysis_users', return_value=[]):
        record = delete_sessions(tmp_path, [str(selected)], state=state, confirmed=True)
    assert not selected.exists() and current.exists()
    assert record['deleted'] == [str(selected)]


def test_deleting_current_session_clears_project_identity_and_baseline(tmp_path):
    current = _session(tmp_path)
    state = {'session_workspace': str(current), 'output': str(current / 'simulation'),
             'loaded_output': str(current / 'simulation'), 'config_text': 'a: 1',
             'active_project_directory': str(tmp_path / 'projects' / 'p'),
             'active_project_id': 'p', 'active_project_name': '旧项目',
             'active_project_revision_id': 'r000001',
             'saved_component_signatures': {'config': 'old'}, 'state_revision': 8,
             'state_persistence_session': current.name, 'ui_persistence_signature': 'old',
             'project_working_set': {'runs': [str(current / 'simulation')]}}
    record = delete_sessions(tmp_path, [str(current)], state=state, confirmed=True)
    assert state['session_workspace'] != str(current)
    assert 'config_text' not in state
    assert not any(key in state for key in ('active_project_directory', 'active_project_id',
                                            'active_project_name', 'active_project_revision_id',
                                            'saved_component_signatures'))
    assert state['project_working_set'] == {'runs': [], 'analyses': [], 'comparisons': []}
    assert 'state_persistence_session' not in state and 'ui_persistence_signature' not in state
    assert state['state_revision'] == 1
    metadata = tmp_path / '.pyteck/state/sessions' / (state['session_workspace'].split('\\')[-1].split('/')[-1] + '.json')
    assert json.loads(metadata.read_text(encoding='utf-8'))['state']['project_working_set']['runs'] == []
    assert not (tmp_path / '.cache/ui-session.json').exists()


def test_delete_metadata_failure_keeps_new_session_available(tmp_path):
    current = _session(tmp_path)
    state = {'session_workspace': str(current), 'output': str(current / 'simulation'),
             'config_text': 'workers: 1'}
    with patch('pyteck.respecth.ui_state.persist_session_state', side_effect=OSError('disk busy')):
        record = delete_sessions(tmp_path, [str(current)], state=state, confirmed=True)
    assert record['deleted'] == [str(current)] and not current.exists()
    assert state['state_persistence_error'] == 'disk busy'
    assert not current.exists()


def test_permanent_delete_skips_active_session_and_removes_idle_results(tmp_path):
    import os, threading
    from pyteck.respecth.session_maintenance import delete_sessions
    idle = _session(tmp_path)
    active = _session(tmp_path)
    lock=active/'simulation/run.lock'
    lock.write_text(json.dumps({'pid':os.getpid(),'thread':threading.get_ident()}),encoding='utf-8')
    report=delete_sessions(tmp_path,[str(idle),str(active)],confirmed=True)
    assert report['deleted']==[str(idle.resolve())]
    assert len(report['skipped'])==1 and active.exists()
    assert not idle.exists() and not (tmp_path/'.pyteck/trash').exists()


def test_permanent_delete_keeps_referenced_results_and_requires_confirmation(tmp_path):
    import pytest
    from pyteck.respecth.session_maintenance import delete_sessions
    target=_session(tmp_path)
    source=_session(tmp_path)
    (source/'job.json').write_text(json.dumps({'history_path':str(target/'simulation/cache.h5')}),encoding='utf-8')
    with pytest.raises(ValueError,match='明确确认'):
        delete_sessions(tmp_path,[str(target)])
    report=delete_sessions(tmp_path,[str(target)],confirmed=True)
    assert len(report['skipped'])==1 and not report['deleted']
    assert target.exists()
