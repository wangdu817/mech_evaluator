import json
import os
import threading
from unittest.mock import patch

import pytest

from pyteck.respecth import project_storage as storage
from pyteck.respecth.session_maintenance import (
    session_preview, delete_sessions,
)


def fixture(root):
    session = storage.new_session(root)
    case = session / 'simulation/cache/case.h5'
    case.parent.mkdir(parents=True)
    case.write_bytes(b'numerical-data')
    return session, case


def test_archived_original_provenance_does_not_pin_temporary_session(tmp_path):
    from pyteck.respecth.session_maintenance import reference_users
    session, case = fixture(tmp_path)
    project = tmp_path / 'projects/saved'
    project.mkdir(parents=True)
    (project / 'manifest.json').write_text(json.dumps({'mechanism': {
        'provenance': {'inputs': {'path': {'path': str(case), 'sha256': 'original'}}}}}))
    assert reference_users(tmp_path, [session]) == []


def test_permanent_delete_includes_results_and_preserves_projects(tmp_path):
    session, case = fixture(tmp_path)
    saved = tmp_path / 'projects/keep/result.h5'
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b'saved')
    report = delete_sessions(tmp_path, [str(session)], confirmed=True)
    assert report['deleted'] == [str(session)]
    assert not session.exists() and not case.exists()
    assert saved.read_bytes() == b'saved'
    assert not (tmp_path / '.pyteck/trash').exists()


def test_external_reference_blocks_only_its_session(tmp_path):
    session, case = fixture(tmp_path)
    other = storage.new_session(tmp_path)
    (other / 'job.json').write_text(json.dumps({'history_path': str(case)}), encoding='utf-8')
    report = delete_sessions(tmp_path, [str(session)], confirmed=True)
    assert report['skipped'] and session.exists()


def test_changed_session_is_skipped_after_preview(tmp_path):
    session, case = fixture(tmp_path)
    preview = session_preview(tmp_path, [str(session)])
    case.write_bytes(b'changed-after-preview')
    report = delete_sessions(tmp_path, [str(session)], confirmed=True, preview=preview)
    assert not report['deleted']
    assert '重新预览' in report['skipped'][0]['reason']
    assert case.read_bytes() == b'changed-after-preview'


def test_link_escape_and_selection_outside_workspace_are_not_recycled(tmp_path):
    session, case = fixture(tmp_path)
    assert session_preview(tmp_path, [str(tmp_path.parent)])['blocked']
    outside = tmp_path.parent / 'external-data'
    outside.mkdir(exist_ok=True)
    link = session / 'link'
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip('Symlink permission unavailable')
    with pytest.raises(ValueError):
        session_preview(tmp_path, [str(session)])
    assert outside.exists() and case.exists()


def test_active_analysis_process_and_other_writer_lease_block_recycle(tmp_path):
    from pyteck.respecth.ui_state import touch_viewer_lease
    session, case = fixture(tmp_path)
    class Process:
        pid = 12345
        info = {'pid': 12345, 'cmdline': ['python', '-m', 'pyteck.respecth.analysis_job', str(case.parent/'job.json')],
                'cwd': str(tmp_path)}
    with patch('psutil.process_iter', return_value=[Process()]):
        assert any('工况分析运行中' in item['reason'] for item in session_preview(tmp_path, [str(session)])['blocked'])
    touch_viewer_lease(tmp_path, 'other-view', session_id=session.name)
    assert session_preview(tmp_path, [str(session)])['blocked']
    assert not session_preview(tmp_path, [str(session)], view_id='other-view')['blocked']


def test_recycling_browsed_other_session_detaches_view_and_preserves_current_draft(tmp_path):
    current, _ = fixture(tmp_path)
    other, case = fixture(tmp_path)
    state = {'session_workspace': str(current), 'output': str(current/'simulation'),
             'loaded_output': str(other/'simulation'), 'loaded_source_output': str(other/'simulation'),
             'loaded_run': object(), 'config_text': 'solver: {}'}
    report = delete_sessions(tmp_path, [str(other)], state=state, confirmed=True)
    assert 'loaded_run' not in state and 'loaded_output' not in state
    assert state['session_workspace']==str(current) and state['config_text']=='solver: {}'
    assert report['deleted'] == [str(other)] and not case.exists()


def test_other_durable_working_set_prevents_recycle(tmp_path):
    session, _ = fixture(tmp_path)
    durable = tmp_path/'.pyteck/state/sessions/other.json'
    durable.parent.mkdir(parents=True)
    durable.write_text(json.dumps({'state': {'project_working_set': {'runs': [str(session/'simulation')]}}}), encoding='utf-8')
    assert session_preview(tmp_path,[str(session)])['blocked']


def test_legacy_unregistered_analysis_is_part_of_its_session(tmp_path):
    session, _ = fixture(tmp_path)
    analysis = tmp_path/'results/analysis'/('temporary-'+session.name+'-interrupted')
    analysis.mkdir(parents=True)
    (analysis/'report.json').write_text('{"status":"completed","case":{"id":"point"}}',encoding='utf-8')
    (analysis/'matrix.h5').write_bytes(b'numerical-data')
    preview = session_preview(tmp_path,[str(session)])
    assert str(analysis) in preview['targets']
    result = delete_sessions(tmp_path,[str(session)],confirmed=True)
    assert result['deleted'] == [str(session)]
    assert not analysis.exists()


def test_run_manifest_protects_dependencies_without_opening_duplicate_cache(tmp_path, monkeypatch):
    from pathlib import Path
    target, history = fixture(tmp_path)
    other = storage.new_session(tmp_path)/'runs/main'
    cache = other/'cache/case.json'
    cache.parent.mkdir(parents=True)
    cache.write_text('{}',encoding='utf-8')
    (other/'manifest.json').write_text(json.dumps({'results':[{'history_path':str(history)}]}),encoding='utf-8')
    original = Path.read_text
    def read_metadata(path, *args, **kwargs):
        if path == cache:
            raise AssertionError('Duplicate per-case cache should not be opened')
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'read_text',read_metadata)
    preview=session_preview(tmp_path,[str(target)])
    assert any(item['path']==str(other/'manifest.json') for item in preview['blocked'])
