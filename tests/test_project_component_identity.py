"""Repeated continue/save cycles do not duplicate materialized components."""
import json
from pathlib import Path
from unittest.mock import patch

from pyteck.respecth.project_repository import (save_revision, materialize_revision,
                                               project_for_revision)
from pyteck.respecth.project_storage import new_session
from pyteck.respecth.project_actions import save_current_project


def test_repeated_materialize_continue_save_keeps_stable_component_ids(tmp_path):
    one, two, analysis = [tmp_path / name for name in ('one', 'two', 'analysis')]
    for run, label in ((one, 'one'), (two, 'two')):
        run.mkdir()
        (run / 'manifest.json').write_text(json.dumps({'status': 'completed',
            'config': {'label': label}, 'cases': [], 'results': []}), encoding='utf-8')
    analysis.mkdir()
    (analysis / 'report.json').write_text(json.dumps({'case': {'id': 'case-one'},
        'settings': {'rop': True}, 'status': 'completed'}), encoding='utf-8')
    revision = save_revision(tmp_path, 'component-test', run_output=one,
        runs=[{'id': 'run-two', 'path': two}], analyses=[analysis], config={})
    project = project_for_revision(revision)
    for index in range(3):
        session = new_session(tmp_path)
        view = materialize_revision(revision, session)
        primary, other = view / 'runs/main', view / 'runs/run-two'
        postprocessing = session / 'postprocessing'
        postprocessing.mkdir()
        (postprocessing / 'scoring.yaml').write_text(f'marker: {index}', encoding='utf-8')
        state = {'workspace_root': str(tmp_path), 'session_workspace': str(session),
            'config_text': f'workers: {index + 2}', 'active_project_directory': str(project),
            'active_project_revision_id': revision.name, 'loaded_output': str(other),
            'loaded_work_output': str(postprocessing),
            'project_working_set': {'runs': [str(primary), str(other)],
                                    'analyses': [str(view / 'analysis/000')]}}
        with patch('pyteck.respecth.ui_state.read_only_guard', return_value=None), \
             patch('pyteck.respecth.project_actions.invalidate_catalog'):
            revision = save_current_project(tmp_path, state)
        assert {p.name for p in (revision / 'runs').iterdir()} == {'main', 'run-two'}
        assert len(list((revision / 'analysis').glob('*/report.json'))) == 1
        assert not (revision / 'runs/main/scoring.yaml').exists()
        assert (revision / 'runs/run-two/scoring.yaml').read_text(encoding='utf-8').strip() == f'marker: {index}'


def test_primary_run_does_not_switch_when_new_session_run_is_selected(tmp_path):
    session = new_session(tmp_path)
    runs = [session / 'runs' / label for label in ('first', 'second')]
    for run in runs:
        run.mkdir(parents=True)
        (run / 'manifest.json').write_text(json.dumps({'status': 'completed',
            'config': {'label': run.name}, 'cases': [], 'results': []}), encoding='utf-8')
    state = {'workspace_root': str(tmp_path), 'session_workspace': str(session),
             'config_text': 'workers: 1', 'loaded_output': str(runs[0])}
    with patch('pyteck.respecth.ui_state.read_only_guard', return_value=None), \
         patch('pyteck.respecth.project_actions.invalidate_catalog'):
        first = save_current_project(tmp_path, state, name='primary',
                                     attachment_additions={'runs/main': runs[0]})
        assert json.loads((first / 'runs/main/manifest.json').read_text())['config']['label'] == 'first'
        state['loaded_output'] = str(runs[1])
        state['config_text'] = 'workers: 2'
        second = save_current_project(tmp_path, state, attachment_additions={})
        assert {path.name for path in (second/'runs').iterdir()} == {'main'}
        third = save_current_project(tmp_path, state, attachment_additions={'runs/second': runs[1]})
    assert not first.exists()
    assert json.loads((third / 'runs/main/manifest.json').read_text())['config']['label'] == 'first'
    assert len(list((third / 'runs').iterdir())) == 2


def test_application_save_always_includes_results_with_legacy_scope_flags(tmp_path):
    session = new_session(tmp_path)
    run = session / 'runs/main'
    run.mkdir(parents=True)
    (run / 'manifest.json').write_text(json.dumps({'status':'completed', 'config':{}, 'cases':[], 'results':[]}), encoding='utf-8')
    state = {'session_workspace':str(session), 'output':str(run), 'config_text':'workers: 1',
             'project_draft_only':True, 'project_include_results':False,
             'project_working_set':{'excluded_components':['runs']}}
    revision = save_current_project(tmp_path,state,name='complete project')
    assert (revision/'runs/main/manifest.json').is_file()
    identity = json.loads((session/'session.json').read_text())['project_id']
    assert state['active_project_id'] == identity
    assert json.loads((revision/'runs/main/manifest.json').read_text())['project_id'] == identity
