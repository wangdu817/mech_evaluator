"""Small integration check for the five workspaces, without simulation."""
from pathlib import Path
from streamlit.testing.v1 import AppTest


def test_five_workspaces_without_results(tmp_path, monkeypatch):
    monkeypatch.setenv('PYTECK_WORKSPACE', str(tmp_path))
    script = Path(__file__).parents[1] / 'src/pyteck/respecth/app.py'
    app = AppTest.from_file(str(script), default_timeout=30)
    app.session_state['workspace_root'] = str(tmp_path)
    app.session_state['workspace_home_done'] = True
    app.session_state['mechanism_source'] = '填写文件路径'
    app.session_state['data_root'] = str(tmp_path)
    for page in ['data', 'config', 'run', 'results', 'analysis']:
        app.session_state['main_page'] = page
        app.run()
        assert not app.exception, [(e.message) for e in app.exception]
        assert app.radio(key='main_page').value == page
        if page == 'results':
            assert app.segmented_control(key='result_view').value == 'figures'
            assert app.segmented_control(key='result_view').options[0] == '图表'


def test_updating_inputs_preserves_config_and_enters_configuration(tmp_path, monkeypatch):
    import yaml
    repo = Path(__file__).parents[1]
    sample = repo/'examples/respecth'
    monkeypatch.setenv('PYTECK_WORKSPACE', str(tmp_path))
    mechanism = {'id':'h2o2','path':str((sample/'mechanisms/h2o2.yaml').resolve())}
    dataset = str((sample/'synthetic-pfr.xml').resolve())
    config = {'datasets':[dataset], 'mechanisms':[mechanism], 'grid':{'enabled':True,'points':17}, 'scoring':{'species_weights':{'H2':2}}, 'solver':{'verify':True},'figure':{'columns':2}, 'output':str(tmp_path/'simulation')}
    app = AppTest.from_file(str(repo/'src/pyteck/respecth/app.py'), default_timeout=30)
    for k,v in {'workspace_home_done':True,'workspace_root':str(tmp_path),'data_root':str(sample),'config_text':yaml.safe_dump(config),'input_datasets':[dataset],'mechanism_entries':[mechanism],'mechanism_list_yaml':yaml.safe_dump([mechanism]),'mechanism_source':'填写文件路径'}.items():
        app.session_state[k] = v
    app.run()
    assert not app.exception
    next(b for b in app.button if b.label=='应用输入并配置任务').click().run()
    assert not app.exception, [e.message for e in app.exception]
    actual = yaml.safe_load(app.session_state['config_text'])
    assert actual['grid'] == config['grid'] and actual['scoring'] == config['scoring']
    assert app.session_state['main_page']=='config'
