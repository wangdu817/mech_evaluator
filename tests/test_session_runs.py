"""A preview and the eventual launch must share one reuse plan."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from pyteck.respecth.session_runs import plan_session_run, reuse_directories


def fixture(tmp_path):
    session = tmp_path / 'sessions/session'
    output = session / 'runs/main'
    output.mkdir(parents=True)
    config = {'datasets': [], 'mechanisms': [], 'solver': {'rtol': 1e-9}}
    (output / 'manifest.json').write_text(json.dumps({'config': config}), encoding='utf-8')
    return session, output, config


def test_changed_task_preview_and_launch_share_output_and_automatic_reuse(tmp_path):
    session, old, config = fixture(tmp_path)
    state = {'session_workspace': str(session), 'output': str(old)}
    changed = {**config, 'solver': {'rtol': 1e-10}, 'reuse_results': ['manual']}
    preview = plan_session_run(dict(changed), state, tmp_path)
    launch = plan_session_run(dict(changed), state, tmp_path)
    assert preview == launch
    assert preview['output'] != str(old)
    assert preview['reuse_results'] == [str(tmp_path / 'manual'), str(old)]
    state['output'] = launch['output']
    after_launch = plan_session_run(dict(changed), state, tmp_path)
    assert after_launch['reuse_results'] == preview['reuse_results']


def test_manual_removal_keeps_automatic_source(tmp_path):
    session, old, config = fixture(tmp_path)
    state = {'session_workspace': str(session), 'output': str(old)}
    changed = {**config, 'solver': {'rtol': 1e-10}, 'reuse_results': ['manual']}
    first = plan_session_run(changed, state, tmp_path)
    second = plan_session_run({**changed, 'reuse_results': []}, state, tmp_path)
    assert second['output'] == first['output']
    assert second['reuse_results'] == [str(old)]


def test_same_task_resume_and_force_new_preserve_old_run(tmp_path):
    session, old, config = fixture(tmp_path)
    state = {'session_workspace': str(session), 'output': str(old)}
    assert plan_session_run(dict(config), state, tmp_path)['output'] == str(old)
    forced = plan_session_run(dict(config), state, tmp_path, force_new=True)
    assert forced['output'] != str(old)
    assert (old / 'manifest.json').is_file()
    assert str(old) in forced['reuse_results']


def test_active_owner_and_outside_planned_target_are_protected(tmp_path):
    session, old, config = fixture(tmp_path)
    state = {'session_workspace': str(session), 'output': str(old)}
    with patch('pyteck.respecth.run_ownership.run_owner', return_value={'active': True}):
        with pytest.raises(ValueError, match='尚未结束'):
            plan_session_run({**config, 'solver': {'rtol': 2e-9}}, state, tmp_path)


def test_reuse_paths_are_normalized_once(tmp_path):
    assert reuse_directories(' "cache"\ncache\n\n', tmp_path) == [str(tmp_path / 'cache')]
