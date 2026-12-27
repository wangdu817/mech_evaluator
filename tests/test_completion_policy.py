"""Completion replaces optional re-solves while retaining history integrity."""
from copy import deepcopy
import json

import h5py
import pytest

from pyteck.respecth.recovery import completed_result, verified_history


def legacy_result(tmp_path):
    path = tmp_path/'old.h5'
    with h5py.File(path, 'w') as history:
        history.attrs['case_id'] = 'case'
        history.attrs['complete'] = True
        history.attrs['validation'] = json.dumps({'requested':False,'passed':False})
        history.create_dataset('temperature', data=[300.,1000.])
        history.create_dataset('mole_fractions', data=[[1.],[1.]])
    return {'case_id':'case', 'status':'unverified', 'predictions':{'X':1.},
            'history_path':str(path), 'reason':'Numerical validation disabled or not passed',
            'validation':{'requested':False,'passed':False}, 'metadata':{}}


def test_legacy_completed_result_is_usable_without_modifying_source(tmp_path):
    result = legacy_result(tmp_path)
    original = deepcopy(result)
    path = tmp_path/'old.h5'
    before = path.read_bytes()
    accepted = completed_result(result)
    assert accepted['status'] == 'success' and verified_history(accepted)
    assert accepted['validation']['method'] == 'solver_completion'
    assert result == original and path.read_bytes() == before


@pytest.mark.parametrize('damage',['missing','identity','incomplete','nan','prediction'])
def test_incomplete_or_wrong_results_are_not_accepted(tmp_path, damage):
    result = legacy_result(tmp_path)
    path = tmp_path/'old.h5'
    if damage == 'missing':
        path.unlink()
    elif damage == 'prediction':
        result['predictions']['X'] = float('nan')
    else:
        with h5py.File(path, 'r+') as history:
            if damage == 'identity': history.attrs['case_id'] = 'different'
            elif damage == 'incomplete': history.attrs['complete'] = False
            else: history['mole_fractions'][-1] = [float('nan')]
    assert completed_result(result)['status'] == 'unverified'


def test_legacy_verify_flag_is_ignored():
    from pyteck.respecth.backends.config import validate_backend_config
    assert validate_backend_config({'verify':True})['verify'] is False
    assert validate_backend_config({'verify':False})['verify'] is False


def test_summary_accepts_completed_legacy_results(tmp_path):
    from pyteck.respecth.reporting import summarize_run
    result = legacy_result(tmp_path)
    manifest = {'status':'completed', 'config':{'output':str(tmp_path)},
        'cases':[{'id':'case','kind':'jsr','experiment_id':'exp','group_id':'group',
                  'point_indices':[0],'mechanism':{'id':'gas'},'condition':{}}],
        'experiments':[{'id':'exp','path':'data.xml'}], 'results':[result]}
    summary = summarize_run(manifest)
    assert summary['successful_cases'] == 1 and not summary['failures']
    assert summary['numerically_verified'] == 0
    assert result['status'] == 'unverified'


def test_retiring_option_keeps_unchanged_configuration_check(tmp_path):
    import yaml
    from pyteck.respecth.ui_state import durable_state, restore_durable_state, precheck_signature, precheck_valid
    path = tmp_path/'input.xml'
    path.write_text('original', encoding='utf-8')
    old = {'datasets':[str(path)], 'mechanisms':[{'id':'gas'}], 'solver':{'verify':False}}
    current = {**old, 'solver':{}}
    signature = precheck_signature(old, ['gas'], tmp_path, _include_retired_verify=True)
    state = {'config_text':yaml.safe_dump(current), 'checked_text':yaml.safe_dump(old),
        'run_mechanism_ids':['gas'], 'checked_mechanisms':['gas'], 'checked_signature':signature,
        'precheck_report':{}, 'confirmation_context':signature, 'confirmed':True}
    payload = durable_state(state)
    restored = restore_durable_state(payload, workspace_root=tmp_path)
    assert precheck_valid(restored, root=tmp_path) and restored['confirmed']
    path.write_text('changed', encoding='utf-8')
    restored = restore_durable_state(payload, workspace_root=tmp_path)
    assert not precheck_valid(restored, root=tmp_path)
