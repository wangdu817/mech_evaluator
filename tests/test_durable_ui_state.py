"""Recovery integrity and isolation tests; all data lives in pytest fixtures."""
from copy import deepcopy
import json
import os
import shutil

import pytest

from pyteck.respecth.ui_state import (
    active_session_writer, component_signatures, durable_state,
    heartbeat_session_lease, read_only_guard,
    recover_session,
    load_durable_state, persist_session_state, restore_durable_state,
    restore_session_state, save_durable_state, state_path, touch_viewer_lease,
)


def example_state(root, identity='one'):
    session = root / 'sessions' / identity
    session.mkdir(parents=True)
    return {'workspace_root': str(root), 'session_workspace': str(session),
            'config_text': 'datasets: []\nsolver: {verify: true}\n',
            'advanced_config_text': 'broken: [',
            'figure_columns': 2, 'analysis_species_multi': ['OH'],
            'analysis_comparison_view': [str(session / 'views'), 'comparison-id'],
            'active_project_id': 'project-id', 'active_project_revision_id': 'r1',
            'active_project_name': '甲胺', 'project_working_set': {'runs': ['first']},
            'worker': object(), 'analysis_process': object()}


def test_roundtrip_keeps_pending_edits_and_context_without_runtime_objects(tmp_path):
    state = example_state(tmp_path)
    path = state_path(tmp_path, 'one')
    envelope = save_durable_state(path, state, viewer_id='view-one', expected_revision=0)
    assert envelope['revision'] == 1
    restored = load_durable_state(path, workspace_root=tmp_path)
    assert restored['config_text'] == state['config_text']
    assert restored['advanced_config_text'] == 'broken: ['
    assert restored['analysis_species_multi'] == ['OH']
    assert restored['figure_columns'] == 2
    assert restored['project_working_set'] == {'runs': ['first']}
    assert restored['analysis_comparison_view'] == state['analysis_comparison_view']
    assert not {'worker', 'analysis_process', 'loaded_run'} & set(restored)


def test_per_session_files_and_revision_conflict_never_overwrite(tmp_path):
    first = example_state(tmp_path)
    second = example_state(tmp_path, 'two')
    persist_session_state(tmp_path, first, expected_revision=0)
    persist_session_state(tmp_path, second, expected_revision=0)
    path = state_path(tmp_path, 'one')
    before = path.read_bytes()
    with pytest.raises(ValueError, match='其他视图'):
        save_durable_state(path, first, viewer_id='other', expected_revision=0)
    assert path.read_bytes() == before
    assert state_path(tmp_path, 'two').is_file()
    assert not (tmp_path / '.cache/ui-session.json').exists()


def test_corrupt_state_does_not_destroy_file_or_current_view(tmp_path):
    path = state_path(tmp_path, 'bad')
    path.parent.mkdir(parents=True)
    path.write_text('broken json')
    state = {'loaded_output': 'keep-me'}
    assert restore_session_state(tmp_path, state, session_id='bad') is None
    assert state['loaded_output'] == 'keep-me'
    assert 'state_restore_error' in state
    assert path.read_text() == 'broken json'


def test_external_recovery_paths_are_rejected_before_state_application(tmp_path):
    state = example_state(tmp_path)
    payload = durable_state(state)
    payload['state']['analysis_directories'] = [str(tmp_path.parent / 'escape')]
    with pytest.raises(ValueError, match='超出工作区'):
        restore_durable_state(payload, workspace_root=tmp_path)
    with pytest.raises(ValueError, match='身份无效'):
        state_path(tmp_path, '../escape')


def test_session_file_restores_and_other_view_is_detected(tmp_path):
    state = example_state(tmp_path)
    save_durable_state(state_path(tmp_path, 'one'), state)
    restored = {}
    restore_session_state(tmp_path, restored, session_id='one')
    assert restored['config_text'] == state['config_text']
    touch_viewer_lease(tmp_path, 'viewer-one', session_id='one')
    assert active_session_writer(tmp_path, state['session_workspace'], 'viewer-two')
    assert not active_session_writer(tmp_path, state['session_workspace'], 'viewer-one')


def test_copy_or_output_move_does_not_mark_unchanged_components_dirty(tmp_path):
    source = tmp_path / 'source'
    figures = source / 'figures'
    figures.mkdir(parents=True)
    (figures / 'curve.svg').write_text('<svg>same</svg>')
    state = {'config_text': 'output: source\nsolver: {verify: true}',
             'loaded_output': str(source), 'loaded_work_output': str(source),
             'loaded_run': ({'run_id': 'stable', 'results': []},)}
    before = component_signatures(state)
    moved = tmp_path / 'moved'
    shutil.copytree(source, moved)
    state.update(config_text='output: moved\nsolver: {verify: true}',
                 loaded_output=str(moved), loaded_work_output=str(moved))
    assert component_signatures(state) == before


def test_unknown_runtime_controls_are_not_coerced_to_strings(tmp_path):
    state = example_state(tmp_path)
    state['analysis_cache_plan'] = [object()]
    state['analysis_object'] = object()
    payload = durable_state(state)
    assert 'analysis_cache_plan' not in payload['state']
    assert 'analysis_object' not in payload['state']


def test_write_lock_blocks_without_touching_old_payload(tmp_path):
    state = example_state(tmp_path)
    path = state_path(tmp_path, 'one')
    save_durable_state(path, state)
    original = path.read_bytes()
    import time
    from pyteck.respecth.workspace_locks import acquire
    with acquire(path.with_suffix('.json.lck'), 'exclusive', time.monotonic()):
        with pytest.raises(ValueError, match='另一视图'):
            save_durable_state(path, state)
    assert path.read_bytes() == original


def test_conflicted_view_does_not_keep_competing_writer_lease_alive(tmp_path):
    state = example_state(tmp_path)
    state['viewer_id'] = 'second-view'
    touch_viewer_lease(tmp_path, 'first-view', session_id='one')
    assert read_only_guard(tmp_path, state)
    assert heartbeat_session_lease(tmp_path, state) is None
    assert state['session_writer_conflict']
    assert not (tmp_path / '.pyteck/state/viewers/second-view.json').exists()


def test_refresh_ignores_disconnected_connection_but_blocks_live_tab(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS
    from streamlit.runtime import Runtime
    from pyteck.respecth import ui_state
    monkeypatch.setattr(ui_state, '_viewer_connection', lambda: {
        'server_pid': os.getpid(), 'connection_id': 'old-socket'})
    touch_viewer_lease(tmp_path, 'old-view', session_id='one')
    monkeypatch.setattr(Runtime, 'exists', classmethod(lambda cls: True))
    connected = set()
    monkeypatch.setattr(Runtime, 'instance', classmethod(lambda cls: NS(
        is_active_session=lambda identity: identity in connected)))
    assert not active_session_writer(tmp_path, tmp_path/'one', 'new-view')
    connected.add('old-socket')
    assert active_session_writer(tmp_path, tmp_path/'one', 'new-view')


def test_dead_server_lease_does_not_block_refresh_or_session_list(tmp_path, monkeypatch):
    from pyteck.respecth import ui_state
    monkeypatch.setattr(ui_state, '_viewer_connection', lambda:{'server_pid':9999999,'connection_id':'old'})
    touch_viewer_lease(tmp_path, 'old-server-view', session_id='one')
    monkeypatch.setattr('psutil.pid_exists', lambda pid:False)
    assert not active_session_writer(tmp_path, tmp_path/'one', 'new-view')
    monkeypatch.setattr('psutil.pid_exists', lambda pid:True)
    assert active_session_writer(tmp_path, tmp_path/'one', 'new-view')


def test_conflict_is_rechecked_and_latest_revision_restored(tmp_path, monkeypatch):
    import streamlit as st
    from pyteck.respecth import ui_state
    state = example_state(tmp_path)
    persist_session_state(tmp_path, state, expected_revision=0)
    # Model the newly connected page waiting for the old lease to expire.
    state.update(startup_restored=True, session_writer_conflict=True,
                 viewer_id='new-view', config_text='stale browser state')
    monkeypatch.setattr(st, 'session_state', state)
    monkeypatch.setattr(ui_state, '_query_session', lambda st: 'one')
    monkeypatch.setattr(ui_state, 'active_session_writer', lambda *args: 'busy')
    ui_state.restore_session_into_streamlit(tmp_path)
    assert state['session_writer_conflict']
    monkeypatch.setattr(ui_state, 'active_session_writer', lambda *args: None)
    ui_state.restore_session_into_streamlit(tmp_path)
    assert not state.get('session_writer_conflict')
    assert state['config_text'] != 'stale browser state'


def test_recover_session_replaces_without_merging_and_retains_original(tmp_path):
    first = example_state(tmp_path)
    first['viewer_id'] = 'first-view'
    first.pop('worker'); first.pop('analysis_process')
    persist_session_state(tmp_path, first, expected_revision=0)
    second = example_state(tmp_path, 'two')
    second['figure_columns'] = 4
    second['viewer_id'] = 'second-view'
    persist_session_state(tmp_path, second, expected_revision=0)
    # The target is idle after its old browser disconnects.
    (tmp_path / '.pyteck/state/viewers/second-view.json').unlink()
    first['figure_only_first'] = 'must not merge'
    recover_session(tmp_path, first, 'two')
    assert first['figure_columns'] == 4
    assert 'figure_only_first' not in first
    assert first['viewer_id'] == 'first-view'
    assert first['session_workspace'].endswith('two')
    assert load_durable_state(state_path(tmp_path, 'one'))['figure_only_first'] == 'must not merge'


def test_recover_session_owned_by_another_view_keeps_current_state(tmp_path):
    first = example_state(tmp_path)
    first['viewer_id'] = 'first-view'
    second = example_state(tmp_path, 'two')
    second['viewer_id'] = 'second-view'
    persist_session_state(tmp_path, second, expected_revision=0)
    before = dict(first)
    with pytest.raises(ValueError, match='其他浏览器'):
        recover_session(tmp_path, first, 'two')
    assert first == before
