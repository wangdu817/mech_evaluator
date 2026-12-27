"""Stage 1 UI entry points on an isolated workspace and actual Cantera worker."""
import json
from pathlib import Path
import shutil

import pytest
import yaml
from streamlit.runtime.memory_media_file_storage import MemoryMediaFileStorage
from streamlit.testing.v1 import AppTest

from pyteck.respecth.project_repository import open_revision, revision_info, save_revision
from pyteck.respecth.ui_summary import scope_summary
from tests.test_experiment_discovery import check_experiments_in_table


REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'src/pyteck/respecth/app.py'


@pytest.fixture
def small_workspace(tmp_path, monkeypatch):
    root = tmp_path / 'w'
    root.mkdir()
    (root.parent / 'mech').mkdir()
    monkeypatch.setenv('PYTECK_WORKSPACE', str(root))
    examples = REPO / 'examples/respecth'
    xml = root / 'synthetic-ignition.xml'
    shutil.copy2(examples / 'synthetic-ignition.xml', xml)
    hydrogen = root / 'h2o2.yaml'
    shutil.copy2(examples / 'mechanisms/h2o2.yaml', hydrogen)
    gri = root / 'gri30.yaml'
    shutil.copy2(examples / 'mechanisms/gri30.yaml', gri)
    config = {'datasets': [xml.name],
              'mechanisms': [{'id': 'A', 'path': hydrogen.name}, {'id': 'B', 'path': gri.name}],
              'output': 'runs/main', 'workers': 1, 'grid': {'enabled': False}}
    return root, xml, config


def app_for(root):
    app = AppTest.from_file(str(SCRIPT), default_timeout=60)
    for key, value in dict(workspace_root=str(root), workspace_home_done=True,
                           data_root=str(root), mechanism_source='填写文件路径').items():
        app.session_state[key] = value
    return app


def button(app, label):
    return next(w for w in app.button if w.label == label)


def assert_clean(app):
    assert not app.exception, [item.message for item in app.exception]
    assert not app.error, [item.value for item in app.error]


def upload(app, config):
    next(w for w in app.file_uploader if w.label == '导入运行配置').upload(
        'synthetic.yaml', yaml.safe_dump(config).encode(), 'application/yaml').run()
    button(app, '使用导入配置').click().run()
    assert_clean(app)


def work_page(app, page):
    app.radio(key='main_page').set_value(page).run()
    assert_clean(app)


def confirm(app, count):
    button(app, '检查任务条件').click().run()
    assert_clean(app)
    plan = app.session_state['selection_prechecked']['plan']
    assert len(plan.case_ids) == len(set(plan.case_ids)) == count
    app.checkbox(key='confirmed').check().run()
    assert_clean(app)
    return plan


def audit_worker(app, plan, target, *, force=False, cached=False):
    if force:
        app.radio(key='run_strategy').set_value('全部重算').run()
        button(app, '全部重算').click().run()
        assert 'worker' not in app.session_state or not app.session_state['worker'].is_alive()
        button(app, '确认并开始全部重算').click().run()
    else:
        button(app, '开始 / 继续运行').click().run()
    assert_clean(app)
    worker = app.session_state['worker']
    worker.join(timeout=120)
    assert not worker.is_alive()
    output = Path(app.session_state['output'])
    manifest_path = target.with_name(target.stem + '-manifest.json')
    receipt_path = target.with_name(target.stem + '-confirmed-plan.json')
    shutil.copy2(output / 'manifest.json', manifest_path)
    shutil.copy2(output / 'confirmed-plan.json', receipt_path)
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
    submitted = manifest['submitted_cases']
    hits = [row['case_id'] for row in manifest['cache_hits']]
    wanted = set(plan.case_ids)
    out = sorted(set(submitted) - wanted)
    duplicates = len(submitted) - len(set(submitted))
    audit = {'plan_id': receipt['plan_id'], 'planned_case_ids': receipt['case_ids'],
             'worker_candidates': receipt['candidate_case_ids'], 'submitted_case_ids': submitted,
             'cache_hits': manifest['cache_hits'], 'outside': out, 'duplicates': duplicates,
             'not_submitted': sorted(wanted - set(submitted)), 'status': manifest['status'],
             'force_rerun': manifest['execution']['force_rerun'],
             'manifest': str(manifest_path), 'confirmed_plan': str(receipt_path),
             'result_statuses': {row['case_id']: row['status'] for row in manifest['results']}}
    target.write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding='utf-8')
    assert manifest['status'] == 'completed'
    assert receipt['plan_id'] == plan.plan_id
    assert set(receipt['case_ids']) == wanted
    assert not out and duplicates == 0
    assert set(submitted) == set(receipt['candidate_case_ids'])
    assert set(submitted) | set(hits) == wanted
    assert bool(hits) == cached
    assert manifest['execution']['force_rerun'] == force
    app.run()
    assert_clean(app)
    return output


def test_r01_r02_r03_worker_scope_download_and_project_roundtrip(small_workspace, monkeypatch):
    root, xml, config = small_workspace
    download = {}
    load = MemoryMediaFileStorage.load_and_get_id

    def capture(storage, path_or_data, mimetype, kind, filename=None):
        if filename == 'config.yaml' and mimetype == 'application/yaml':
            download['data'] = path_or_data
        return load(storage, path_or_data, mimetype, kind, filename)

    monkeypatch.setattr(MemoryMediaFileStorage, 'load_and_get_id', capture)
    app = app_for(root).run()
    assert_clean(app)
    upload(app, config)
    check_experiments_in_table(app, [])
    assert not app.session_state['input_datasets']
    check_experiments_in_table(app, [str(xml)])
    assert app.session_state['input_datasets'] == [str(xml)]
    button(app, '应用输入并配置任务').click().run()
    before = confirm(app, 6)
    work_page(app, 'data')
    app.multiselect(key='input_run_ids').unselect('B').run()
    assert 'selection_prechecked' not in app.session_state
    work_page(app, 'run')
    assert app.session_state['requested_navigation'] == 'run'
    assert 'worker' not in app.session_state
    button(app, '留在当前页').click().run()
    button(app, '应用输入并配置任务').click().run()
    assert next(w for w in app.download_button if w.label == '下载配置').disabled
    final = confirm(app, 3)
    assert final.plan_id != before.plan_id and set(final.case_ids) < set(before.case_ids)
    next(w for w in app.download_button if w.label == '下载配置').click().run()
    assert_clean(app)
    exported = yaml.safe_load(download['data'])
    assert exported['datasets'] == [str(xml)]
    assert [item['id'] for item in exported['mechanisms']] == ['A']
    (root / 'downloaded.yaml').write_bytes(download['data'].encode()
        if isinstance(download['data'], str) else download['data'])
    button(app, '前往运行').click().run()
    first = audit_worker(app, final, root / 'cold-audit.json')
    button(app, '刷新本次缓存统计').click().run()
    audit_worker(app, final, root / 'warm-audit.json', cached=True)
    app.text_input(key='project_save_name').set_value('T03 project').run()
    additions = app.multiselect(key='project_add_attachments')
    first_id = additions.options[0]
    additions.select(first_id).run()
    app.button(key='project_save').click().run()
    assert_clean(app)
    directory = Path(app.session_state['active_project_directory'])
    revision = open_revision(directory)
    assert revision_info(revision)['attachments'] == [first_id]
    shutil.copy2(revision / 'revision.json', root / 'saved-attachment-revision.json')
    shutil.copy2(revision / 'draft.yaml', root / 'saved-draft.yaml')
    stored = yaml.safe_load((root / 'saved-draft.yaml').read_text(encoding='utf-8'))
    assert {item['id'] for item in stored['project_selection']['editing']['config']['mechanisms']} == {'A', 'B'}
    assert stored['project_selection']['applied']['selector']['mechanism_ids'] == ['A']
    second = audit_worker(app, final, root / 'force-audit.json', force=True)
    assert second != first and (first / 'manifest.json').is_file()
    app.button(key='project_save').click().run()
    assert_clean(app)
    assert revision_info(open_revision(directory))['attachments'] == [first_id]
    app.button(key='project_load').click().run()
    if any(item.key == 'project_load_switch' for item in app.selectbox):
        app.selectbox(key='project_load_switch').set_value('清除未保存内容后切换').run()
    app.button(key='project_load_confirm').click().run()
    assert_clean(app)
    assert app.session_state['loaded_run']
    assert app.session_state['input_run_ids'] == ['A']
    assert 'selection_prechecked' not in app.session_state
    work_page(app, 'data')
    assert app.multiselect(key='input_run_ids').value == ['A']
    assert len(app.multiselect(key='input_run_ids').options) == 2
    assert len(app.session_state['input_datasets']) == 1
    session = Path(app.session_state['session_workspace']).name
    for lease in (root / '.pyteck/state/viewers').glob('*.json'):
        record = json.loads(lease.read_text(encoding='utf-8'))
        record['updated_utc'] = '2000-01-01T00:00:00+00:00'
        lease.write_text(json.dumps(record), encoding='utf-8')
    refreshed = app_for(root)
    refreshed.query_params['pyteck_session'] = session
    refreshed.run()
    assert_clean(refreshed)
    assert refreshed.session_state['input_run_ids'] == ['A']
    assert 'selection_prechecked' not in refreshed.session_state
    work_page(refreshed, 'config')
    refreshed.text_area(key='advanced_config_text').set_value('solver: [').run()
    work_page(refreshed, 'results')
    assert refreshed.session_state['loaded_run']
    removal = refreshed.multiselect(key='project_remove_attachments')
    removal.select(first_id).run()
    assert refreshed.button(key='project_save').disabled
    next(widget for widget in refreshed.checkbox if widget.label == '确认移除所列附件').check().run()
    refreshed.button(key='project_save').click().run()
    assert_clean(refreshed)
    removed = open_revision(directory)
    assert revision_info(removed)['attachments'] == []
    shutil.copy2(removed / 'revision.json', root / 'confirmed-removal-revision.json')


def test_r04_alias_guard_after_per_mechanism_grid_aggregation(small_workspace):
    root, _, config = small_workspace
    config['mechanisms'][1] = {'id': 'B', 'path': 'h2o2.yaml',
                               'grid': {'enabled': True, 'mode': 'count', 'points': 5}}
    app = app_for(root).run()
    upload(app, config)
    button(app, '应用输入并配置任务').click().run()
    button(app, '检查任务条件').click().run()
    assert not app.exception
    messages = [message.value for message in app.error]
    assert any('duplicate case_id' in message and 'A (' in message and 'B (' in message for message in messages)
    assert next(w for w in app.download_button if w.label == '下载配置').disabled
    work_page(app, 'run')
    assert button(app, '开始 / 继续运行').disabled
    app.radio(key='run_strategy').set_value('全部重算').run()
    assert button(app, '全部重算').disabled
    assert not any(w.label == '确认并开始全部重算' for w in app.button)
    assert 'worker' not in app.session_state


def test_pending_grid_ignition_and_invalid_yaml_keep_saved_views_available(small_workspace):
    root, _, config = small_workspace
    app = app_for(root).run()
    upload(app, config)
    button(app, '应用输入并配置任务').click().run()
    confirm(app, 6)
    app.checkbox(key='grid_enabled_input').check().run()
    assert next(w for w in app.download_button if w.label == '下载配置').disabled
    work_page(app, 'run')
    assert app.session_state['requested_navigation'] == 'run'
    button(app, '放弃编辑并继续').click().run()
    assert button(app, '开始 / 继续运行').disabled
    work_page(app, 'config')
    confirm(app, 6)
    app.checkbox(key='ignition_fallback_enabled').uncheck().run()
    assert button(app, '检查任务条件').disabled
    work_page(app, 'run')
    assert app.session_state['requested_navigation'] == 'run'
    button(app, '应用并继续').click().run()
    assert yaml.safe_load(app.session_state['config_text'])['solver']['ignition_fallback'] == 'none'
    assert button(app, '开始 / 继续运行').disabled
    work_page(app, 'config')
    app.text_area(key='advanced_config_text').set_value('solver: [').run()
    work_page(app, 'results')
    assert app.segmented_control(key='result_view').value == 'figures'
    assert 'worker' not in app.session_state


def test_historical_project_without_selector_requires_explicit_choice(small_workspace):
    root, xml, config = small_workspace
    config['datasets'] = [str(xml)]
    for entry in config['mechanisms']:
        entry['path'] = str(root / entry['path'])
    save_revision(root, 'legacy', config=config)
    app = app_for(root).run()
    app.button(key='project_load').click().run()
    if any(item.key == 'project_load_switch' for item in app.selectbox):
        app.selectbox(key='project_load_switch').set_value('清除未保存内容后切换').run()
    app.button(key='project_load_confirm').click().run()
    assert_clean(app)
    assert any('历史选择未知' in item.value for item in app.warning)
    assert app.multiselect(key='input_run_ids').value == []
    assert app.session_state['input_datasets'] == []
    work_page(app, 'run')
    assert button(app, '开始 / 继续运行').disabled


def test_scope_summary_reports_both_directions(tmp_path):
    old, common, new = (str(tmp_path / f'{label}.xml') for label in ('old', 'common', 'new'))
    manifest = {'experiments': [{'path': old}, {'path': common}],
                'cases': [{'mechanism': {'id': 'old'}}, {'mechanism': {'id': 'common'}}]}
    status = scope_summary(manifest, {'datasets': [common, new]}, ['common', 'new'])
    assert status['missing_xml'] == [new] and status['extra_xml'] == [old]
    assert status['missing_mechanisms'] == ['new'] and status['extra_mechanisms'] == ['old']
    assert not status['same_scope']


def test_legacy_session_with_unapplied_mechanism_edit_cannot_check_or_run(small_workspace):
    root, xml, config = small_workspace
    config['datasets'] = [str(xml)]
    for entry in config['mechanisms']:
        entry['path'] = str(root / entry['path'])
    config['output'] = str(root / 'runs' / 'main')
    app = app_for(root)
    for key, value in {'main_page': 'run', 'config_text': yaml.safe_dump(config),
                       'run_mechanism_ids': ['A', 'B'], 'input_run_ids': ['A'],
                       'input_datasets': [str(xml)]}.items():
        app.session_state[key] = value
    app.run()
    assert_clean(app)
    assert button(app, '开始 / 继续运行').disabled
    assert app.session_state['selection_editing']['selector']['mechanism_ids'] == ['A']
    assert app.session_state['selection_applied']['selector']['mechanism_ids'] == ['A', 'B']
    work_page(app, 'config')
    assert app.session_state['requested_navigation'] == 'config'
    button(app, '应用并继续').click().run()
    assert_clean(app)
    confirm(app, 3)
