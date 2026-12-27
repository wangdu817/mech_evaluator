"""Numerical retries preserve verified physical results and their provenance."""
from copy import deepcopy
from dataclasses import asdict, replace
import json
from pathlib import Path

import h5py
from tests.test_t06_contract import record
import pytest

from pyteck.respecth.models import CaseResult, RunConfig
from pyteck.respecth.runner import prepare_run
from pyteck.respecth.case_reuse import reuse_successful_cases
from pyteck.respecth.workload import preview_workload


@pytest.fixture
def saved_cases(tmp_path, monkeypatch):
    monkeypatch.setenv('PYTECK_WORKSPACE', str(tmp_path))
    repo = Path(__file__).parents[1]
    old = tmp_path / 'old'
    config = RunConfig.from_dict({'datasets': [str(repo/'examples/respecth/synthetic-jsr.xml')],
        'mechanisms': [{'id':'h2o2','path':str(repo/'examples/respecth/mechanisms/h2o2.yaml')}],
        'output':str(old), 'grid':{'enabled':False}}, tmp_path)
    experiments, cases, _ = prepare_run(config)
    values = []
    for index, case in enumerate(cases):
        path = old / (case.id + '.h5')
        result = record(case, path)
        values.append(asdict(result if index == 0 else replace(result, status='solver_failed')))
    (old/'manifest.json').write_text(json.dumps({'status':'completed', 'config':config.to_dict(),
        'cases':[asdict(c) for c in cases], 'results':values,
        'experiments':[asdict(e) for e in experiments]}), encoding='utf-8')
    return config, cases, old


@pytest.mark.parametrize('settings', [
    {'rtol':1e-8,'atol':1e-14}, {'steady_threshold':1e-7}, {'steady_floor':1e-6},
])
def test_numerical_changes_keep_success_and_retry_only_failed(saved_cases, settings):
    config, originals, old = saved_cases
    config = replace(config, output=str(old.parent/'new'), solver=settings,
                     reuse_results=[str(old)], retry_failed=True)
    _, cases, _ = prepare_run(config)
    assert {c.id for c in cases} != {c.id for c in originals}
    before = {p:p.read_bytes() for p in old.iterdir() if p.is_file()}
    reusable = {}
    restored = reuse_successful_cases(cases, config, reusable)
    assert restored[0].id == originals[0].id
    assert restored[0].config == originals[0].config
    assert restored[1].id == cases[1].id and restored[1].config == cases[1].config
    assert len(reusable) == 1
    plan = preview_workload(cases, config)['totals']
    assert plan['success'] == 1 and plan['new_solves'] == 1
    assert before == {p:p.read_bytes() for p in before}
    assert reuse_successful_cases(cases, config, {}, force=True) == cases


@pytest.mark.parametrize('change', ['energy', 'temperature', 'composition', 'mechanism', 'target', 'initialization'])
def test_physical_changes_cannot_reuse_success(saved_cases, change):
    config, originals, old = saved_cases
    cases = deepcopy(originals)
    for case in cases:
        case.id = 'changed-' + case.id
        if change == 'energy': case.config['energy'] = 'on'
        elif change == 'temperature': case.condition.temperature += 10
        elif change == 'composition': case.condition.composition['H2'] += .01
        elif change == 'mechanism': case.mechanism.sha256 = 'different'
        elif change == 'target': case.targets[0]['units'] = 'different'
        else: case.config['initialization'] = 'continuation'
    config = replace(config, output=str(old.parent/'new'), reuse_results=[str(old)])
    reusable = {}
    assert reuse_successful_cases(cases, config, reusable) == cases
    assert not reusable


def test_inconsistent_history_and_source_engine_are_rejected(saved_cases):
    config, originals, old = saved_cases
    config = replace(config, output=str(old.parent/'new'), solver={'rtol':1e-8}, reuse_results=[str(old)])
    _, cases, _ = prepare_run(config)
    source = old / 'manifest.json'
    data = json.loads(source.read_text(encoding='utf-8'))
    data['cases'][0]['id'] = 'unknown-engine'
    data['results'][0]['case_id'] = 'unknown-engine'
    with h5py.File(data['results'][0]['history_path'], 'r+') as history:
        history.attrs['case_id'] = 'unknown-engine'
    source.write_text(json.dumps(data), encoding='utf-8')
    reusable = {}
    reuse_successful_cases(cases, config, reusable)
    assert not reusable


def test_changed_frozen_model_inputs_are_not_eligible_for_tolerance_reuse(saved_cases):
    from pyteck.respecth.models import digest
    config, originals, old = saved_cases
    cases = deepcopy(originals)
    for case in cases:
        mechanism = case.mechanism
        mechanism.provenance['inputs']['unused'] = {'path':'unused-thermo.dat', 'sha256':'new-unused-species'}
        mechanism.sha256 = digest({'inputs':mechanism.provenance['inputs'],
            'resolved':Path(mechanism.path).read_text(encoding='utf-8'),
            'phase':mechanism.phase, 'cantera':mechanism.provenance['cantera'],
            'map':mechanism.species_map})
        case.id = 'new-' + case.id
    config = replace(config, output=str(old.parent/'new'), reuse_results=[str(old)])
    reusable = {}
    restored = reuse_successful_cases(cases, config, reusable)
    assert restored == cases and not reusable


def test_tampered_frozen_mechanism_is_not_used_to_relax_identity(saved_cases):
    config, originals, old = saved_cases
    config = replace(config, output=str(old.parent/'new'), solver={'rtol':1e-8}, reuse_results=[str(old)])
    _, cases, _ = prepare_run(config)
    mechanism = Path(originals[0].mechanism.path)
    mechanism.write_text(mechanism.read_text(encoding='utf-8')+'\n# unverified change\n',encoding='utf-8')
    reusable = {}
    reuse_successful_cases(cases, config, reusable)
    assert not reusable


def test_current_output_matching_does_not_pollute_other_sessions_cache(saved_cases, monkeypatch):
    from pyteck.respecth import workload
    config, _, old = saved_cases
    config = replace(config, output=str(old.parent/'new'), solver={'rtol':1e-8},
                     reuse_results=[str(old)], retry_failed=True)
    _, cases, _ = prepare_run(config)
    shared = {}
    monkeypatch.setattr(workload, 'reusable_results', lambda *args, **kwargs: shared)
    assert preview_workload(cases, config)['totals']['success'] == 1
    assert not shared


def test_actual_runner_submits_only_failed_case(computed_workspace):
    from pyteck.respecth.runner import run_project
    root, session, old, data = computed_workspace
    manifest_path = old/'manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    success = manifest['results'][0]['case_id']
    manifest['results'][1].update(status='solver_failed', reason='Retry fixture')
    manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
    source_bytes = manifest_path.read_bytes()
    config = RunConfig.from_dict({**data, 'output':str(session/'runs/retry'),
        'solver':{'verify':True,'rtol':1e-8},
        'reuse_results':[str(old)], 'retry_failed':True}, root)
    completed = run_project(config)
    assert completed['status'] == 'completed'
    assert len(completed['submitted_cases']) == 1
    assert len(completed['cache_hits']) == 1
    assert completed['cache_hits'][0]['case_id'] == success
    assert len(completed['results']) == 2
    assert source_bytes == manifest_path.read_bytes()
    # Mixed old-success/new-retry provenance survives project save and load.
    import yaml
    from pyteck.respecth.project_actions import save_current_project
    from pyteck.respecth.project_repository import materialize_revision
    from pyteck.respecth.runner import load_run
    state = {'session_workspace':str(session), 'output':config.output,
             'config_text':yaml.safe_dump(config.to_dict())}
    saved = save_current_project(root, state, name='失败重试成果')
    view = materialize_revision(saved, root/'sessions/reopened')
    _, _, restored_cases, restored_results = load_run(view/'runs/main')
    cached = next(c for c in restored_cases if c.id == success)
    assert cached.config['rtol'] == data['solver'].get('rtol', 1e-9)
    assert next(r for r in restored_results if r.case_id == success).status == 'success'


# Real solver fixture, shared with the existing storage integration tests.
from tests.test_real_storage_workflow import computed_workspace
