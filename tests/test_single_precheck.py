"""One configuration check supports execution; results never require it."""
from pathlib import Path
import shutil
import yaml
from streamlit.testing.v1 import AppTest


def configured_app(tmp_path):
    repo = Path(__file__).parents[1]
    inputs = tmp_path / 'precheck-inputs'; inputs.mkdir(exist_ok=True)
    shutil.copy2(repo/'examples/respecth/synthetic-jsr.xml', inputs/'synthetic-jsr.xml')
    shutil.copy2(repo/'examples/respecth/mechanisms/h2o2.yaml', inputs/'h2o2.yaml')
    dataset = str(inputs/'synthetic-jsr.xml')
    mechanisms = [{'id':'h2o2','path':str(inputs/'h2o2.yaml')}]
    config = {'datasets':[dataset], 'mechanisms':mechanisms, 'solver':{'verify':True},
              'grid':{'enabled':False}, 'output':str(tmp_path/'runs/main')}
    app = AppTest.from_file(str(repo/'src/pyteck/respecth/app.py'), default_timeout=60)
    for key,value in {'workspace_root':str(tmp_path), 'workspace_home_done':True,
        'main_page':'config', 'data_root':str(repo/'examples/respecth'),
        'config_text':yaml.safe_dump(config), 'input_datasets':[dataset],
        'mechanism_entries':mechanisms, 'mechanism_list_yaml':yaml.safe_dump(mechanisms),
        'mechanism_source':'填写文件路径'}.items():
        app.session_state[key] = value
    return app


def test_configuration_check_is_not_repeated_on_run_page(tmp_path, monkeypatch):
    from pyteck.respecth import runner
    monkeypatch.setenv('PYTECK_WORKSPACE', str(tmp_path))
    calls = []
    prepare = runner.prepare_run
    def counted(*args, **kwargs):
        calls.append(1)
        return prepare(*args, **kwargs)
    monkeypatch.setattr(runner, 'prepare_run', counted)
    app = configured_app(tmp_path).run()
    assert next(b for b in app.button if b.label == '前往运行').disabled
    next(b for b in app.button if b.label == '检查任务条件').click().run()
    assert not app.exception and not app.error
    assert len(calls) == 1
    assert next(b for b in app.button if b.label == '前往运行').disabled
    app.checkbox(key='confirmed').check().run()
    assert not next(b for b in app.button if b.label == '前往运行').disabled
    next(b for b in app.button if b.label == '前往运行').click().run()
    assert not app.exception and not app.error
    assert len(calls) == 1
    assert app.session_state['main_page'] == 'run'
    assert app.selectbox(key='task_advanced_linear_solver').value == 'dense'
    assert any(b.label == '应用求解器设置' for b in app.button)
    assert '预检查本次选择' not in [b.label for b in app.button]
    assert 'confirmed' not in [c.key for c in app.checkbox]
    assert not next(b for b in app.button if b.label == '开始 / 继续运行').disabled
    app.radio(key='main_page').set_value('results').run()
    assert not app.exception
    assert not any('预检查' in b.label or '检查任务' in b.label for b in app.button)
    for page in ['config', 'data', 'config', 'run', 'config']:
        app.radio(key='main_page').set_value(page).run()
        assert not app.exception and len(calls) == 1
        assert app.session_state['confirmed']
        if page == 'config':
            assert next(b for b in app.button if b.label == '检查任务条件').disabled
            assert not next(b for b in app.button if b.label == '前往运行').disabled
            assert app.checkbox(key='confirmed').value


def test_report_reminders_do_not_push_actions_down(tmp_path, monkeypatch):
    from pyteck.respecth import runner
    monkeypatch.setenv('PYTECK_WORKSPACE', str(tmp_path))
    prepare = runner.prepare_run
    def noisy(*args, **kwargs):
        experiments, cases, _ = prepare(*args, **kwargs)
        return experiments, cases, [f'测试提醒 {i}' for i in range(60)]
    monkeypatch.setattr(runner, 'prepare_run', noisy)
    app = configured_app(tmp_path).run()
    next(b for b in app.button if b.label == '检查任务条件').click().run()
    assert not app.exception
    assert next(b for b in app.button if b.label == '前往运行').disabled
    report = next(e for e in app.expander if e.label.startswith('检查报告与提醒'))
    assert not report.proto.expanded
    assert len(report.warning) == 60


def test_changed_input_or_solver_requires_new_check_and_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv('PYTECK_WORKSPACE', str(tmp_path))
    app = configured_app(tmp_path).run()
    next(b for b in app.button if b.label == '检查任务条件').click().run()
    app.checkbox(key='confirmed').check().run()
    data = yaml.safe_load(app.session_state['config_text'])
    path = Path(data['datasets'][0])
    path.write_text(path.read_text(encoding='utf-8')+'\n<!-- changed input -->\n', encoding='utf-8')
    app.run()
    assert next(b for b in app.button if b.label == '前往运行').disabled
    assert not next(b for b in app.button if b.label == '检查任务条件').disabled
    next(b for b in app.button if b.label == '检查任务条件').click().run()
    assert not app.checkbox(key='confirmed').value
    assert next(b for b in app.button if b.label == '前往运行').disabled
    app.checkbox(key='confirmed').check().run()
    app.session_state['config_text'] = yaml.safe_dump({**data, 'solver':{'rtol':1e-8}})
    app.run()
    assert next(b for b in app.button if b.label == '前往运行').disabled


def test_restored_check_keeps_selected_subset_of_mechanisms(tmp_path, monkeypatch):
    import json
    from pyteck.respecth.project_storage import new_session
    from pyteck.respecth.ui_state import restore_durable_state
    monkeypatch.setenv('PYTECK_WORKSPACE', str(tmp_path))
    app = configured_app(tmp_path)
    config = yaml.safe_load(app.session_state['config_text'])
    config['mechanisms'].append({**config['mechanisms'][0], 'id':'second'})
    app.session_state['config_text'] = yaml.safe_dump(config)
    app.session_state['mechanism_entries'] = config['mechanisms']
    app.session_state['mechanism_list_yaml'] = yaml.safe_dump(config['mechanisms'])
    app.session_state['run_mechanism_ids'] = ['h2o2']
    app.run()
    next(b for b in app.button if b.label == '检查任务条件').click().run()
    app.checkbox(key='confirmed').check().run()
    session_id = Path(app.session_state['session_workspace']).name
    payload = json.loads((tmp_path/'.pyteck/state/sessions'/f'{session_id}.json').read_text(encoding='utf-8'))
    # Also support a restored selection whose catalog key is not present.
    payload['state'].pop('run_mechanism_options', None)
    restored = restore_durable_state(payload, workspace_root=tmp_path)
    restored.pop('viewer_id', None)
    restored.pop('state_revision', None)
    new = new_session(tmp_path)
    resumed = configured_app(tmp_path)
    for key,value in {**restored, 'session_workspace':str(new), 'output':str(new/'runs/main')}.items():
        resumed.session_state[key] = value
    resumed.run()
    assert not resumed.exception
    assert resumed.session_state['run_mechanism_ids'] == ['h2o2']
    assert next(b for b in resumed.button if b.label == '前往运行').disabled
    next(b for b in resumed.button if b.label == '检查任务条件').click().run()
    assert not resumed.checkbox(key='confirmed').value


def test_run_page_solver_changes_are_shared_with_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv('PYTECK_WORKSPACE', str(tmp_path))
    app = configured_app(tmp_path)
    app.session_state['main_page'] = 'run'
    app.run()
    assert not app.exception
    app.selectbox(key='task_advanced_linear_solver').select('adaptive_preconditioned')
    app.number_input(key='task_advanced_rtol').set_value(1e-8)
    next(b for b in app.button if b.label == '应用求解器设置').click().run()
    assert not app.exception and not app.error
    solver = yaml.safe_load(app.session_state['config_text'])['solver']
    assert solver['linear_solver'] == 'adaptive_preconditioned' and solver['rtol'] == 1e-8
    app.radio(key='main_page').set_value('config').run()
    assert not app.exception
    assert app.selectbox(key='task_advanced_linear_solver').value == 'adaptive_preconditioned'
    assert app.number_input(key='task_rtol').value == 1e-8


def test_results_open_without_any_precheck(computed_workspace):
    from pyteck.respecth.runner import load_run
    root, session, output, config = computed_workspace
    app = configured_app(root)
    for key,value in {'main_page':'results', 'session_workspace':str(session),
        'config_text':yaml.safe_dump(config), 'output':str(output),
        'loaded_output':str(output), 'loaded_work_output':str(output),
        'loaded_run':load_run(output)}.items():
        app.session_state[key] = value
    app.run()
    assert not app.exception and not app.error
    assert 'checked_signature' not in app.session_state
    assert app.session_state['loaded_run']
    assert not any('检查' in b.label for b in app.button)


from tests.test_real_storage_workflow import computed_workspace
