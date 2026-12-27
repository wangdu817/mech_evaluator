"""Real repository/context-switch tests guard against lost drafts and views."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pyteck.respecth.project_actions import (
    open_project, switch_permission, working_components,
)
from pyteck.respecth.project_repository import save_revision, project_for_revision
from pyteck.respecth.project_storage import new_session
from pyteck.respecth.ui_state import load_durable_state, state_path


def current_state(root):
    session = new_session(root)
    return {'workspace_root': str(root), 'session_workspace': str(session),
            'output': str(session / 'runs/main'), 'viewer_id': 'first-view',
            'config_text': 'workers: 7\n', 'advanced_config_text': 'unapplied: [',
            'figure_columns': 2, 'analysis_species_multi': ['OH']}


def target_project(root):
    revision = save_revision(root, 'target', config={'workers': 3})
    return project_for_revision(revision)


def test_continue_project_cleans_outgoing_temporary_session(tmp_path):
    state = current_state(tmp_path)
    old = state['session_workspace']
    project = target_project(tmp_path)
    assert switch_permission(state, '保留为未保存会话后切换', tmp_path)
    open_project(tmp_path, state, project, continue_project=True)
    assert not Path(old).exists()
    assert not state_path(tmp_path, Path(old).name).exists()
    assert state['session_workspace'] != old
    assert 'workers: 3' in state['config_text']
    assert 'advanced_config_text' not in state
    assert not any(key.startswith('_switch_') for key in state)


def test_switch_cleans_previous_frozen_view_and_idle_dependencies(tmp_path):
    state = current_state(tmp_path)
    first = target_project(tmp_path)
    second = project_for_revision(save_revision(tmp_path, 'second', config={'workers': 2}))
    open_project(tmp_path, state, first, continue_project=True)
    previous_view = Path(state['opened_project_directory'])
    dependency = new_session(tmp_path)
    frozen = dependency / 'views/old/dependencies/input.xml'
    frozen.parent.mkdir(parents=True)
    frozen.write_text('<experiment/>')
    state['project_working_set']['runs'].append(str(frozen.parent))
    open_project(tmp_path, state, second, continue_project=True)
    assert not previous_view.exists() and dependency.exists()
    assert Path(state['opened_project_directory']).exists()
    assert first.exists() and second.exists()


def test_browse_project_keeps_task_draft_and_association_independent(tmp_path):
    state = current_state(tmp_path)
    state['active_project_name'] = 'working project'
    old = state['session_workspace']
    project = target_project(tmp_path)
    open_project(tmp_path, state, project)
    assert state['config_text'] == 'workers: 7\n'
    assert state['active_project_name'] == 'working project'
    assert state['viewed_project_directory'] == str(project)
    assert state['session_workspace'] != old
    assert not Path(old).exists()


def test_failed_open_rolls_back_context_and_generated_session(tmp_path, monkeypatch):
    from pyteck.respecth import project_repository
    state = current_state(tmp_path)
    old = state['session_workspace']
    project = target_project(tmp_path)
    def failed_materialization(revision, session):
        partial = Path(session) / 'views/partial'
        partial.mkdir(parents=True)
        (partial / 'incomplete').write_text('partial')
        raise ValueError('injected materialize failure')
    monkeypatch.setattr(project_repository, 'materialize_revision', failed_materialization)
    with pytest.raises(ValueError, match='injected'):
        open_project(tmp_path, state, project, continue_project=True)
    assert state['session_workspace'] == old
    assert state['config_text'] == 'workers: 7\n'
    assert state['figure_columns'] == 2
    assert len(list((tmp_path / 'sessions').iterdir())) == 1
    assert not any(key.startswith('_switch_') for key in state)


def test_active_analysis_prevents_switch_before_new_session_or_save(tmp_path):
    state = current_state(tmp_path)
    old = state['session_workspace']
    state['analysis_process'] = SimpleNamespace(poll=lambda: None)
    with pytest.raises(ValueError, match='活动计算或分析'):
        switch_permission(state, '保存后切换', tmp_path)
    assert state['session_workspace'] == old
    assert not (tmp_path / 'projects').exists()
    assert len(list((tmp_path / 'sessions').iterdir())) == 1


def test_cancel_does_not_write_or_replace_current_session(tmp_path):
    state = current_state(tmp_path)
    assert not switch_permission(state, '取消', tmp_path)
    assert not (tmp_path / '.pyteck/state').exists()


def test_working_set_expands_analysis_batch_without_saving_batch_as_case(tmp_path):
    state = current_state(tmp_path)
    base = Path(state['session_workspace'])
    child = base / 'analysis/task'; child.mkdir(parents=True)
    (child / 'report.json').write_text(json.dumps({'case': {'id': 'one'}}))
    batch = base / 'analysis-batches/batch'; batch.mkdir(parents=True)
    (batch / 'report.json').write_text(json.dumps({'analysis_directories': [str(child)]}))
    state['project_working_set'] = {'runs': [], 'analyses': [str(batch)]}
    assert working_components(state)['analyses'] == [str(child)]
