"""Application saves merge attachments and publish atomically."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from pyteck.respecth import project_repository as repo
from pyteck.respecth.project_actions import save_current_project
from pyteck.respecth.project_storage import new_session


def test_draft_can_be_saved_before_first_case_commits(tmp_path):
    session = new_session(tmp_path)
    output = session / 'runs/main'
    output.mkdir(parents=True)
    (output / 'manifest.json').write_text(json.dumps({'status': 'running',
        'cases': [{'id': 'pending'}], 'results': []}), encoding='utf-8')
    state = {'session_workspace': str(session), 'output': str(output),
             'config_text': 'workers: 2'}
    with patch('pyteck.respecth.live_snapshot.create_completed_snapshot',
               side_effect=AssertionError('No numerical snapshot exists yet')):
        revision = save_current_project(tmp_path, state, name='计算前保存')
    assert yaml.safe_load((revision / 'draft.yaml').read_text()) == {'workers': 2}
    assert not (revision / 'runs').exists()
    assert json.loads((output / 'manifest.json').read_text())['status'] == 'running'


def test_draft_save_retires_old_revisions_and_keeps_archived_attachments(tmp_path):
    run = tmp_path / 'old-run'; run.mkdir()
    (run / 'manifest.json').write_text('{"status":"completed","cases":[],"results":[]}')
    (run / 'figures').mkdir()
    (run / 'figures/old.png').write_bytes(b'old')
    analysis = tmp_path / 'old-analysis'; analysis.mkdir()
    (analysis / 'report.json').write_text('{"case":{"id":"old"}}')
    old = repo.save_revision(tmp_path, '覆写', run_output=run, analyses=[analysis], config={})
    project = repo.project_for_revision(old)
    middle = repo.save_revision(tmp_path, project=project, config={'workers': 1})
    state = {'active_project_directory': str(project), 'active_project_revision_id': middle.name,
             'config_text': 'workers: 3'}
    latest = save_current_project(tmp_path, state)
    assert not old.exists() and not middle.exists()
    assert list((project / 'revisions').iterdir()) == [latest]
    assert (latest / 'runs/main/manifest.json').is_file()
    assert (latest / 'runs/main/figures/old.png').read_bytes() == b'old'
    assert (latest / 'analysis/000/report.json').is_file()
    assert not (latest / 'dependencies').exists()
    assert len(repo.list_projects(tmp_path)[0]['revisions']) == 1
    assert repo.open_revision(project) == latest
    assert (run / 'figures/old.png').read_bytes() == b'old'
    # A stale view is rejected even though its old saved directory is gone.
    with pytest.raises(ValueError, match='其他视图更新'):
        repo.save_revision(tmp_path, project=project, expected_revision=middle.name, config={})


def test_failed_overwrite_keeps_last_project_and_can_retry(tmp_path):
    old = repo.save_revision(tmp_path, '事务', config={'workers': 1})
    project = repo.project_for_revision(old)
    state = {'active_project_directory': str(project), 'active_project_revision_id': old.name,
             'config_text': 'workers: 2'}
    real = repo.atomic_json
    def fail(path, data):
        if Path(path).name == 'project.json':
            raise OSError('disk full')
        return real(path, data)
    with patch.object(repo, 'atomic_json', side_effect=fail):
        with pytest.raises(OSError, match='disk full'):
            save_current_project(tmp_path, state)
    assert repo.open_revision(project) == old
    assert state['active_project_revision_id'] == old.name
    latest = save_current_project(tmp_path, state)
    assert latest.exists() and not old.exists()


def test_locked_old_revision_is_reported_and_retried_on_unchanged_save(tmp_path, caplog):
    state = {'config_text': 'workers: 1'}
    old = save_current_project(tmp_path, state, name='占用重试')
    state['config_text'] = 'workers: 2'
    real = repo._rmtree
    def busy(path, **kwargs):
        if Path(path) == old:
            raise PermissionError('locked')
        return real(path, **kwargs)
    with patch.object(repo, '_rmtree', side_effect=busy):
        latest = save_current_project(tmp_path, state)
    assert repo.open_revision(latest.parent.parent) == latest
    assert state['project_cleanup_pending'] == [old.name]
    assert '清理失败' in caplog.text and old.name in caplog.text
    assert old.exists()
    assert save_current_project(tmp_path, state) == latest
    assert not old.exists() and not state['project_cleanup_pending']


def test_obsolete_analysis_directories_are_not_resurrected(tmp_path):
    session = new_session(tmp_path)
    old = session / 'analysis/old'; old.mkdir(parents=True)
    (old / 'report.json').write_text('{"case":{"id":"old"}}')
    run = session / 'runs/current'; run.mkdir(parents=True)
    (run / 'manifest.json').write_text('{"status":"completed","cases":[],"results":[]}')
    state = {'session_workspace': str(session), 'output': str(run), 'config_text': 'workers: 1',
             'loaded_output': str(session / 'runs/previous'),
             'analysis_directories': [str(old)],
             'project_working_set': {'runs': [], 'primary_run': str(session / 'runs/previous'),
                                     'analyses': [str(old)]}}
    revision = save_current_project(tmp_path, state, name='最新计算')
    assert not (revision / 'analysis').exists()


def test_deleted_gallery_images_are_not_restored_from_frozen_run(tmp_path):
    session = new_session(tmp_path)
    run = session / 'runs/main'; run.mkdir(parents=True)
    (run / 'manifest.json').write_text('{"status":"completed","cases":[],"results":[]}')
    (run / 'figures').mkdir()
    (run / 'figures/deleted.png').write_bytes(b'obsolete')
    view = session / 'views/current'; (view / 'figures').mkdir(parents=True)
    (view / 'figures/current.png').write_bytes(b'current')
    state = {'session_workspace': str(session), 'output': str(run), 'loaded_output': str(run),
             'loaded_work_output': str(view), 'config_text': 'workers: 1'}
    revision = save_current_project(tmp_path, state, name='当前图表')
    assert not (revision / 'runs/main/figures/deleted.png').exists()
    assert (revision / 'runs/main/figures/current.png').read_bytes() == b'current'
    assert (run / 'figures/deleted.png').exists()
