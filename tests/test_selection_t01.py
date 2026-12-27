from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest
import yaml

from pyteck.respecth import ui_data_selection
from pyteck.respecth.cases import ensure_unique_case_ids
from pyteck.respecth.models import RunConfig
from pyteck.respecth.runner import prepare_run
from pyteck.respecth.selection_service import (
    ExperimentSelection, allowed_case_ids, apply_selection, confirm_selection,
    edit_selection, export_runnable_yaml, import_v1_selection, precheck_selection,
    project_selection_state, restore_project_selection, selection_precheck_valid,
    validate_dispatch_case_ids,
)
from pyteck.respecth.ui_state import (
    dirty_components, durable_state, mark_saved, precheck_signature, precheck_valid,
    restore_durable_state,
)


@pytest.fixture
def selection_config(tmp_path, monkeypatch):
    import cantera

    monkeypatch.setenv('PYTECK_WORKSPACE', str(tmp_path))
    xml = tmp_path / 'synthetic-ignition.xml'
    shutil.copyfile(Path(__file__).resolve().parents[1] / 'examples/respecth' / xml.name, xml)
    mechanisms = []
    for name in ('h2o2', 'gri30'):
        path = tmp_path / f'{name}.yaml'
        shutil.copyfile(Path(cantera.__file__).parent / 'data' / path.name, path)
        mechanisms.append({'id': name, 'path': str(path)})
    return {'datasets': [str(xml)], 'mechanisms': mechanisms, 'output': str(tmp_path / 'out')}


def _plan(config):
    return prepare_run(RunConfig.from_dict(config))[1]


def _edit(state, config, root, ids, *, table=None, manual=''):
    selection = ExperimentSelection.from_sources(
        config['datasets'] if table is None else table, manual, root)
    edit_selection(state, config, selection, ids, root=root)


def test_r01_unapplied_mechanism_edit_blocks_legacy_check(selection_config):
    config = selection_config
    ids = ['h2o2', 'gri30']
    signature = precheck_signature(config, ids)
    state = {'config_text': yaml.safe_dump(config), 'run_mechanism_ids': ids,
             'input_run_ids': ids[:1], 'checked_mechanisms': ids,
             'checked_signature': signature, 'precheck_report': {}, 'confirmed': True}
    cases = _plan(config)
    allowed = [case.id for case in cases] if precheck_valid(state) else []
    assert len(cases) == 6
    assert not allowed
    assert not state.get('confirmed')


def test_r01_selection_dispatch_receipt(selection_config, tmp_path):
    state = {}
    import_v1_selection(state, selection_config, root=tmp_path)
    full, _, cases, _ = precheck_selection(state, root=tmp_path, output='check-full')
    assert not allowed_case_ids(state, full.plan_id, root=tmp_path)
    confirm_selection(state, full.plan_id, root=tmp_path)
    full_ids = allowed_case_ids(state, full.plan_id, root=tmp_path)
    assert len(full.case_ids) == len(full_ids) == 6
    assert validate_dispatch_case_ids(state, full.plan_id, full_ids, root=tmp_path) == full_ids
    _edit(state, selection_config, tmp_path, ['h2o2'])
    assert 'selection_prechecked' not in state
    assert 'selection_confirmed' not in state
    blocked_ids = allowed_case_ids(state, full.plan_id, root=tmp_path)
    assert blocked_ids == ()
    with pytest.raises(ValueError, match='outside confirmed scope'):
        validate_dispatch_case_ids(state, full.plan_id, full_ids, root=tmp_path)
    with pytest.raises(ValueError, match='Apply selection'):
        precheck_selection(state, root=tmp_path, output='blocked')
    with pytest.raises(ValueError, match='Apply selection'):
        export_runnable_yaml(state, root=tmp_path)
    with pytest.raises(ValueError, match='stale'):
        confirm_selection(state, full.plan_id, root=tmp_path)
    assert not (tmp_path / 'blocked').exists()

    apply_selection(state, root=tmp_path)
    narrowed, _, reduced, _ = precheck_selection(state, root=tmp_path, output='check-narrowed')
    assert not allowed_case_ids(state, narrowed.plan_id, root=tmp_path)
    confirm_selection(state, narrowed.plan_id, root=tmp_path)
    narrow_ids = allowed_case_ids(state, narrowed.plan_id, root=tmp_path)
    old_case_ids = {case.id for case in cases if case.mechanism.id == 'h2o2'}
    assert {case.mechanism.id for case in reduced} == {'h2o2'}
    assert len(narrow_ids) == 3 and set(narrow_ids) == old_case_ids
    assert validate_dispatch_case_ids(state, narrowed.plan_id, narrow_ids, root=tmp_path) == narrow_ids
    with pytest.raises(ValueError, match='outside confirmed scope'):
        validate_dispatch_case_ids(state, narrowed.plan_id, full_ids, root=tmp_path)
    with pytest.raises(ValueError, match=f'duplicates=.*{narrow_ids[0]}'):
        validate_dispatch_case_ids(state, narrowed.plan_id, (*narrow_ids, narrow_ids[0]), root=tmp_path)
    assert not allowed_case_ids(state, full.plan_id, root=tmp_path)
    receipts = [
        ('confirmed_full', full, full_ids), ('unapplied_edit', full, blocked_ids),
        ('confirmed_narrowed', narrowed, narrow_ids),
    ]
    for phase, plan, allowed in receipts:
        outside = set(allowed) - set(plan.case_ids)
        omitted = set(plan.case_ids) - set(allowed)
        duplicates = len(allowed) - len(set(allowed))
        assert not outside and duplicates == 0
        print(json.dumps({'phase': phase, 'plan_id': plan.plan_id,
                          'planned_case_ids': plan.case_ids, 'allowed_case_ids': allowed,
                          'outside': sorted(outside), 'omitted': sorted(omitted),
                          'duplicates': duplicates}))


@pytest.mark.parametrize('change', ['xml', 'manual', 'mechanism', 'phase', 'map', 'grid', 'ignition'])
def test_r01_scientific_edits_invalidate_immediately(selection_config, tmp_path, change):
    state = {}
    import_v1_selection(state, selection_config, root=tmp_path)
    plan, *_ = precheck_selection(state, root=tmp_path, output='check')
    confirm_selection(state, plan.plan_id, root=tmp_path)
    config = deepcopy(selection_config)
    table, manual = config['datasets'], ''
    mech = config['mechanisms'][0]
    if change == 'xml':
        table = []
    elif change == 'manual':
        manual, table = table[0], []
    elif change == 'mechanism':
        mech['path'] = config['mechanisms'][1]['path']
    elif change == 'phase':
        mech['phase'] = 'ohmech'
    elif change == 'map':
        mech['species_map'] = {'Ar': 'AR'}
    elif change == 'grid':
        config['grid'] = {'enabled': True}
    else:
        config['solver'] = {'ignition_fallback': 'none'}
    _edit(state, config, tmp_path, ['h2o2', 'gri30'], table=table, manual=manual)
    assert 'selection_prechecked' not in state and 'selection_confirmed' not in state
    assert allowed_case_ids(state, plan.plan_id, root=tmp_path) == ()
    with pytest.raises(ValueError, match='Apply selection'):
        precheck_selection(state, root=tmp_path, output='blocked')


@pytest.mark.parametrize('change', ['xml_bytes', 'mechanism_bytes'])
def test_r01_changed_input_bytes_revoke_confirmation(selection_config, tmp_path, change):
    state = {}
    import_v1_selection(state, selection_config, root=tmp_path)
    plan, *_ = precheck_selection(state, root=tmp_path, output='check')
    confirm_selection(state, plan.plan_id, root=tmp_path)
    path = (selection_config['datasets'][0] if change == 'xml_bytes'
            else selection_config['mechanisms'][0]['path'])
    path = Path(path)
    path.write_bytes(path.read_bytes() + b'\n')
    assert not selection_precheck_valid(state, root=tmp_path)
    assert 'selection_confirmed' not in state
    assert not allowed_case_ids(state, plan.plan_id, root=tmp_path)


def test_r02_download_and_project_roundtrip(selection_config, tmp_path):
    state = {}
    extra = tmp_path / 'unselected.xml'
    extra.write_text('<experiment/>')
    config = deepcopy(selection_config)
    config['datasets'].append(str(extra))
    config['dataset_configs'] = {str(extra): {'energy': 'on'},
                                 Path(config['datasets'][0]).name: {'energy': 'off'}}
    _edit(state, config, tmp_path, ['h2o2'], table=[], manual=config['datasets'][0])
    apply_selection(state, root=tmp_path)
    project_draft = tmp_path / 'project-selection.json'
    project_draft.write_text(json.dumps(project_selection_state(state)), encoding='utf-8')
    saved = json.loads(project_draft.read_text(encoding='utf-8'))
    reopened = {}
    restore_project_selection(reopened, saved, root=tmp_path)

    assert project_selection_state(reopened) == saved
    assert len(saved['applied']['config']['mechanisms']) == 2
    assert len(saved['applied']['config']['datasets']) == 2
    assert saved['applied']['selector']['manual'] == selection_config['datasets']
    downloaded = yaml.safe_load(export_runnable_yaml(reopened, root=tmp_path))
    assert [m['id'] for m in downloaded['mechanisms']] == ['h2o2']
    assert downloaded['datasets'] == selection_config['datasets']
    assert set(downloaded['dataset_configs']) == {Path(config['datasets'][0]).name}
    assert len(_plan(downloaded)) == 3

    mark_saved(reopened, ['config'])
    _edit(reopened, config, tmp_path, [], table=[], manual=config['datasets'][0])
    assert dirty_components(reopened) == ['config']
    saved_pending = project_selection_state(reopened)
    restore_project_selection(reopened, saved_pending, root=tmp_path)
    with pytest.raises(ValueError, match='Apply selection'):
        export_runnable_yaml(reopened, root=tmp_path)
    apply_selection(reopened, root=tmp_path)
    restore_project_selection(reopened, project_selection_state(reopened), root=tmp_path)
    with pytest.raises(ValueError, match='Select at least one'):
        export_runnable_yaml(reopened, root=tmp_path)
    assert reopened['selection_applied']['selector']['mechanism_ids'] == []


def test_r02_mechanism_only_edit_is_dirty_in_legacy_state(selection_config):
    state = {'config_text': yaml.safe_dump(selection_config),
             'input_run_ids': ['h2o2', 'gri30'], 'run_mechanism_ids': ['h2o2', 'gri30']}
    mark_saved(state, ['config'])
    state['input_run_ids'] = ['h2o2']
    assert dirty_components(state) == ['config']


def test_r02_session_roundtrip_keeps_selector_revokes_plan(selection_config, tmp_path):
    state = {}
    _edit(state, selection_config, tmp_path, ['gri30'])
    apply_selection(state, root=tmp_path)
    plan, *_ = precheck_selection(state, root=tmp_path, output='check')
    confirm_selection(state, plan.plan_id, root=tmp_path)
    restored = restore_durable_state(durable_state(state), workspace_root=tmp_path)
    assert project_selection_state(restored) == project_selection_state(state)
    assert allowed_case_ids(restored, plan.plan_id, root=tmp_path) == ()
    orphan = project_selection_state(state)
    orphan['editing']['selector']['table'] = ['unknown.xml']
    with pytest.raises(ValueError, match='outside its library'):
        restore_project_selection(restored, orphan, root=tmp_path)
    with pytest.raises(ValueError, match='selection schema'):
        restore_project_selection(restored, selection_config, root=tmp_path)


@pytest.mark.parametrize('per_mechanism_grid', [False, True])
def test_r04_duplicate_alias_is_rejected(selection_config, per_mechanism_grid):
    source = selection_config['mechanisms'][0]
    entries = [{**source, 'id': 'A'}, {**source, 'id': 'B', 'phase': 'ohmech'}]
    if per_mechanism_grid:
        entries[0]['grid'] = {'enabled': False}
    selection_config['mechanisms'] = entries
    with pytest.raises(ValueError, match='duplicate case_id') as error:
        _plan(selection_config)
    for value in ('A', 'B', source['path']):
        assert value in str(error.value)
    print(str(error.value))


def test_r04_renaming_alias_does_not_salt_cache_identity(selection_config):
    original = selection_config['mechanisms'][0]
    selection_config['mechanisms'] = [original]
    first = _plan(selection_config)
    selection_config['mechanisms'] = [{**original, 'id': 'B'}]
    second = _plan(selection_config)
    assert [case.id for case in first] == [case.id for case in second]
    with pytest.raises(ValueError, match=f'duplicate case_id {first[0].id}') as error:
        ensure_unique_case_ids(first + second)
    assert original['path'] in str(error.value) and 'B (' in str(error.value)


def test_r05_clear_empties_manual_input_as_well(tmp_path, monkeypatch):
    state = {'input_datasets': [], 'input_extra': str(tmp_path / 'manual.xml'), 'confirmed': True}
    requested = []

    def button(label, disabled=False):
        if label == '清空实验选择':
            requested.append(disabled)
            return not disabled
        return False

    monkeypatch.setattr(ui_data_selection, 'st', SimpleNamespace(
        session_state=state, text_input=lambda *a, **k: '',
        selectbox=lambda *a, **k: '全部', container=lambda **k: nullcontext(),
        button=button, caption=lambda *a: None, warning=lambda *a: None,
        data_editor=lambda *a, **k: None,
        column_config=SimpleNamespace(CheckboxColumn=lambda *a, **k: None)))
    ui_data_selection.render_experiment_selection([], tmp_path)
    assert requested == [False]
    assert state['input_extra'] == '' and state['input_datasets'] == []
    assert not state.get('confirmed')
    assert not ui_data_selection.dataset_selection_matches_config(
        state, {'datasets': ['manual.xml']}, tmp_path)


def test_r05_selection_sources_hidden_copies_and_reorder(tmp_path):
    left, right = (tmp_path / folder / 'data.xml' for folder in ('left', 'right'))
    for path in (left, right):
        path.parent.mkdir()
        path.write_text('<experiment/>')
    selection = ExperimentSelection.from_sources(
        ['left/data.xml'], f'{left}\nright/data.xml\n', tmp_path)
    items = {item.path: item for item in selection.inventory([str(left)], identify_copies=True)}
    assert items[str(left)].sources == ('table', 'manual')
    assert items[str(right)].sources == ('manual',)
    assert items[str(right)].hidden and items[str(right)].same_name
    assert items[str(right)].copies == (str(left),)
    assert selection.with_visible([str(left)], [str(left)]) == selection
    options = [str(right), str(left)]
    assert selection.with_visible(options, options) == selection
    assert selection.with_visible(options[::-1], options) == selection
    assert selection.without([str(right)]).paths == (str(left),)
    assert selection.with_visible([str(left)], []).paths == (str(right),)
    assert selection.without(selection.paths).paths == ()


def test_r05_empty_applied_selection_cannot_plan_or_export(selection_config, tmp_path):
    state = {}
    _edit(state, selection_config, tmp_path, ['h2o2'], table=[], manual='')
    apply_selection(state, root=tmp_path)
    with pytest.raises(ValueError, match='Select at least one dataset'):
        export_runnable_yaml(state, root=tmp_path)
    with pytest.raises(ValueError, match='Select at least one dataset'):
        precheck_selection(state, root=tmp_path, output='empty')
    assert not (tmp_path / 'empty').exists()



def test_invalid_selection_edit_cannot_reuse_earlier_confirmation(selection_config, tmp_path):
    state = {}
    import_v1_selection(state, selection_config, root=tmp_path)
    plan, *_ = precheck_selection(state, root=tmp_path, output='check')
    confirm_selection(state, plan.plan_id, root=tmp_path)
    with pytest.raises(ValueError, match='Unknown selected mechanism IDs'):
        _edit(state, selection_config, tmp_path, ['missing'])
    assert allowed_case_ids(state, plan.plan_id, root=tmp_path) == ()
    with pytest.raises(ValueError, match='Apply selection'):
        export_runnable_yaml(state, root=tmp_path)
    restore_project_selection(state, project_selection_state(state), root=tmp_path)
    with pytest.raises(ValueError, match='Unknown selected mechanism IDs'):
        apply_selection(state, root=tmp_path)


def test_r04_distinct_mechanism_grid_keeps_other_case_ids(selection_config):
    config = selection_config
    config.update(grid={'enabled': True, 'mode': 'count', 'points': 8})
    before = _plan(config)
    config['mechanisms'][1]['grid'] = {'enabled': True, 'mode': 'count', 'points': 12}
    after = _plan(config)
    assert {c.id for c in before if c.mechanism.id == 'h2o2'} == {
        c.id for c in after if c.mechanism.id == 'h2o2'}
    assert sum(c.mechanism.id == 'gri30' for c in after) > sum(
        c.mechanism.id == 'gri30' for c in before)


def test_r04_copied_aliases_are_rejected_in_aggregate_precheck(selection_config, tmp_path):
    source = Path(selection_config['mechanisms'][0]['path'])
    copy = tmp_path / 'copied.yaml'
    shutil.copyfile(source, copy)
    selection_config['mechanisms'] = [
        {'id': 'A', 'path': str(source), 'grid': {'enabled': False}},
        {'id': 'B', 'path': str(copy)}]
    state = {}
    import_v1_selection(state, selection_config, root=tmp_path)
    with pytest.raises(ValueError, match='Physical mechanism alias conflict') as error:
        precheck_selection(state, root=tmp_path, output='check')
    assert str(source) in str(error.value) and str(copy) in str(error.value)
    assert 'selection_prechecked' not in state


def test_presentation_edit_preserves_existing_plan(selection_config, tmp_path):
    state = {}
    import_v1_selection(state, selection_config, root=tmp_path)
    plan, *_ = precheck_selection(state, root=tmp_path, output='check')
    confirm_selection(state, plan.plan_id, root=tmp_path)
    config = {**selection_config, 'figure': {'rows': 2}, 'scoring': {'custom': True}}
    _edit(state, config, tmp_path, ['h2o2', 'gri30'])
    assert allowed_case_ids(state, plan.plan_id, root=tmp_path) == plan.eligible_case_ids



def test_r05_hidden_manual_path_is_named_and_can_be_removed(tmp_path, monkeypatch):
    shown = str(tmp_path / 'shown' / 'data.xml')
    hidden = str(tmp_path / 'hidden' / 'data.xml')
    state = {'input_datasets': [shown], 'input_extra': hidden}
    warnings, rows = [], []
    remove_hidden = False

    def button(label, disabled=False):
        return remove_hidden and not disabled and label.startswith('移除筛选外已选')

    monkeypatch.setattr(ui_data_selection, 'st', SimpleNamespace(
        session_state=state, text_input=lambda *a, **k: 'shown',
        selectbox=lambda *a, **k: '全部', container=lambda **k: nullcontext(),
        button=button, caption=lambda *a: None, warning=warnings.append,
        data_editor=lambda data, **k: rows.extend(data),
        column_config=SimpleNamespace(CheckboxColumn=lambda *a, **k: None)))
    assert ui_data_selection.render_experiment_selection([shown], tmp_path) == [shown]
    assert state['input_extra'] == hidden
    assert len(rows) == 1 and rows[0]['path'] == shown
    assert hidden in warnings[0] and '手动' in warnings[0]
    remove_hidden = True
    assert ui_data_selection.render_experiment_selection([shown], tmp_path) == [shown]
    assert state['input_extra'] == ''
