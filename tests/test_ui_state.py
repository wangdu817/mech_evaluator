from copy import deepcopy

from pyteck.respecth.ui_state import (merge_inputs, precheck_signature,
    semantic_signature, dirty_components, mark_saved, reset_draft)


def test_input_update_preserves_options_without_mutating_source(tmp_path):
    original = {'mechanisms': [{'id': 'm', 'path': 'old', 'grid': {'points': 17}}],
                'grid': {'enabled': True}, 'solver': {'verify': True},
                'scoring': {'species_weights': {'OH': 2}}, 'custom': {'keep': 3}}
    before = deepcopy(original)
    merged = merge_inputs(original, [tmp_path/'data.xml'], [{'id': 'm', 'path': 'new'}], 'output')
    assert original == before
    assert merged['mechanisms'][0]['grid'] == {'points': 17}
    assert merged['mechanisms'][0]['path'] == 'new'
    assert merged['scoring'] == original['scoring']
    assert merged['custom'] == original['custom']


def test_check_identity_ignores_presentation_but_hashes_input_contents(tmp_path):
    path = tmp_path/'sample.xml'
    path.write_text('first')
    data = {'datasets': [str(path)], 'solver': {'verify': True}}
    first = precheck_signature(data)
    assert precheck_signature({**data, 'workers': 4, 'figure': {'columns': 2}}) == first
    assert semantic_signature('a: 1\nb: 2') == semantic_signature('b: 2\na: 1 # comment')
    path.write_text('second')
    assert precheck_signature(data) != first
    assert precheck_signature({**data, 'solver': {'verify': False}}) == precheck_signature(data)


def test_explicit_solver_defaults_keep_check_and_confirmation():
    from pyteck.respecth.ui_state import apply_config
    data = {'datasets':[], 'mechanisms':[], 'solver':{'verify':True}}
    state = {'config_text':'datasets: []\nmechanisms: []\nsolver: {verify: true}',
             'checked_signature':precheck_signature(data), 'confirmed':True,
             'precheck_report':{'notes':[]}}
    revised = {**data, 'solver':{'verify':True,'backend':'cantera','rtol':1e-9,'linear_solver':'dense'}}
    assert precheck_signature(data) == precheck_signature(revised)
    apply_config(state, revised)
    assert state['checked_signature'] == precheck_signature(data) and state['confirmed']


def test_check_and_confirmation_are_durable_without_runtime_cases(tmp_path):
    from pyteck.respecth.ui_state import durable_state, restore_durable_state, precheck_valid
    config = {'datasets':[], 'mechanisms':[{'id':'gas'}]}
    signature = precheck_signature(config, ['gas'], tmp_path)
    state = {'config_text':__import__('yaml').safe_dump(config), 'run_mechanism_ids':['gas'],
             'checked_signature':signature, 'checked_mechanisms':['gas'], 'prepared_count':2,
             'precheck_report':{'preview':[], 'settings':{}, 'invalid':[], 'notes':['note']},
             'run_config':config, 'confirmation_context':signature, 'confirmed':True,
             'prepared_cases':[object()]}
    payload = durable_state(state)
    restored = restore_durable_state(payload, workspace_root=tmp_path)
    assert restored['confirmed'] and restored['confirmation_context'] == signature
    assert restored['run_config'] == config and restored['prepared_count'] == 2
    assert 'prepared_cases' not in restored
    assert precheck_valid(restored, root=tmp_path)




def test_component_baseline_only_marks_selected_components():
    state = {'config_text': 'datasets: [B]', 'loaded_run': ({'config': {}, 'results': []},)}
    mark_saved(state, ['simulation', 'scoring'])
    assert dirty_components(state) == ['config']
    mark_saved(state, ['config'])
    assert dirty_components(state) == []
    state['config_text'] = 'datasets: [C]'
    assert dirty_components(state) == ['config']


def test_reset_new_session_removes_old_input_and_confirmations():
    state = {'workspace_root': 'keep', 'config_text': 'a: 1', 'confirmed': True,
             'input_datasets': ['old'], 'analysis_cases_multi': ['old'], 'figure_columns': 3}
    reset_draft(state)
    assert state == {'workspace_root': 'keep'}


def test_result_and_analysis_order_does_not_create_unsaved_changes(tmp_path):
    reports = []
    for index in range(2):
        report = tmp_path / str(index)
        report.mkdir()
        (report / 'report.json').write_text('{"value": %d}' % index)
        reports.append(str(report))
    manifest = {'cases': [{'id': 'a'}, {'id': 'b'}],
                'results': [{'case_id': 'a', 'predictions': {'OH': 1}},
                            {'case_id': 'b', 'predictions': {'OH': 2}}]}
    state = {'loaded_run': (manifest,), 'analysis_directories': reports}
    mark_saved(state, ['simulation', 'scoring', 'analysis'])
    manifest['cases'].reverse()
    manifest['results'].reverse()
    state['analysis_directories'] = list(reversed(reports))
    assert dirty_components(state) == []
    manifest['results'][0]['predictions']['OH'] = 3
    assert 'simulation' in dirty_components(state)
