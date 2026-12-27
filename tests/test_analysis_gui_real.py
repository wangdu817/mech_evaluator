"""Offline GUI and worker integration with a generated CHEMKIN-format input."""
import json
from subprocess import TimeoutExpired
from dataclasses import asdict
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest


def real_analysis_app(payload_path, workspace, session):
    import json
    from pathlib import Path
    from types import SimpleNamespace as NS
    from unittest.mock import patch
    import streamlit as st
    from pyteck.respecth import analysis_ui as ui
    from pyteck.respecth.models import case_from_dict, result_from_dict

    data=json.loads(Path(payload_path).read_text(encoding='utf-8'))
    case=case_from_dict(data['case']);result=result_from_dict(data['result'])
    st.session_state.setdefault('analysis_mode','仅敏感性')
    st.session_state.setdefault('analysis_reactions','1')
    st.session_state.setdefault('analysis_species_multi',['H'])
    st.session_state['workspace_root']=workspace
    st.session_state['workspace_home_done']=True
    st.session_state['session_workspace']=session
    st.session_state['loaded_run']=({},[NS(id=case.experiment_id,path='tiny.xml')],[case],[result])
    st.session_state['loaded_output']=str(Path(workspace)/'baseline')
    # The data picker is supplied its one verified case. History reading,
    # cache matching, Popen, worker preparation, integration and exports are real.
    with patch.object(ui,'diagnostic_candidates',return_value=([case],{},[])):
        ui.render_analysis_page()


def test_gui_real_chemkin_sensitivity_completes(monkeypatch, tmp_path_factory):
    import cantera as ct
    from cantera.yaml2ck import convert
    from pyteck.respecth.models import Condition, SimulationCase, DEFAULT_SOLVER
    from pyteck.respecth.cases import prepare_mechanism
    from pyteck.respecth.solvers import simulate_case
    from pyteck.respecth.project_storage import new_session

    root = tmp_path_factory.mktemp("ag")
    monkeypatch.setenv('PYTECK_WORKSPACE',str(root))
    species={s.name:s for s in ct.Species.list_from_file('h2o2.yaml')}
    reaction=ct.Reaction({'H2':1},{'H':2},ct.ArrheniusRate(10.,0,0));reaction.reversible=False
    gas=ct.Solution(thermo='ideal-gas',kinetics='gas',species=[species['H2'],species['H']],reactions=[reaction])
    chem=root/'gas.inp';thermo=root/'therm.dat'
    convert(gas,mechanism_path=chem,thermo_path=thermo)
    mechanism=prepare_mechanism({'id':'tiny','path':str(chem),'thermo':str(thermo),'prepared_dir':str(root/'p')})
    case=SimulationCase('tiny-case','set','dg1',[0],'pfr',
        Condition('temperature',1000.,1000.,101325.,{'H2':1.},residence_time=.05),
        mechanism,{**DEFAULT_SOLVER,'concentration_basis':'wet'},
        [{'key':'h','quantity':'composition','species':'H','units':'mole fraction'}])
    result=simulate_case(case,root/'baseline')
    assert result.status=='success',result.reason
    session=new_session(root)
    payload=root/'payload.json';payload.write_text(json.dumps({'case':asdict(case),'result':asdict(result)}),encoding='utf-8')
    app=AppTest.from_function(real_analysis_app,args=(str(payload),str(root),str(session)),default_timeout=30).run()
    assert not app.exception
    assert not app.error,[e.value for e in app.error]
    # Existing source changed: default protection must hold in the actual GUI.
    chem.write_text(chem.read_text(encoding='utf-8')+'\n! edited after baseline\n',encoding='utf-8')
    app.run()
    assert app.button(key='analysis_start').disabled
    assert any('原始机理输入已修改' in e.value for e in app.error)
    app.checkbox(key='analysis_use_frozen').check().run()
    assert not app.error,[e.value for e in app.error]
    assert not app.button(key='analysis_start').disabled
    app.button(key='analysis_start').click().run()
    assert not app.exception
    assert not app.error,[e.value for e in app.error]
    directory=Path(app.session_state['analysis_directory'])
    worker=app.session_state['analysis_process']
    try:
        worker.wait(timeout=45)
    except TimeoutExpired:
        (directory/'CANCEL').touch()
        worker.terminate();worker.wait(timeout=10)
        pytest.fail('Tiny sensitivity worker exceeded 45 second deadline')
    assert worker.returncode == 0
    report=json.loads((directory/'report.json').read_text(encoding='utf-8'))
    assert report['status']=='completed',report.get('reason')
    assert report['sensitivity']['rows'][0]['status']=='success'
    assert Path(report['sensitivity']['all_species_path']).is_file()
    assert (directory/'sensitivity.png').is_file()
    assert not list(directory.glob('*.pdf'))
    assert not list(directory.glob('*.svg'))
    assert report['source_verification']['explicit_frozen_selection'] is True
    assert report['source_verification']['changed_original_inputs']==[str(chem)]
    assert len(str(directory/'prepared'/('conversion-'+'f'*64+'.log')))<260
    (root/'successful-report.json').write_text(json.dumps(report),encoding='utf-8')
    # Even parseable edits of frozen YAML must fail the full archived identity.
    archived=Path(mechanism.path)
    archived.write_text(archived.read_text(encoding='utf-8')+'\n# tampered frozen artifact\n',encoding='utf-8')
    from pyteck.respecth.analysis_job import run_job
    rejected=run_job(directory/'job.json')
    assert rejected['status']=='failed'
    assert 'identity differs' in rejected['reason']
    # Record reproducible evidence while keeping the tiny artifacts available.
    (root/'gui-evidence.json').write_text(json.dumps({'report':str(root/'successful-report.json'),
        'status':report['status'],'returncode':worker.returncode,'reactions':1,
        'coefficient':report['sensitivity']['rows'][0]['coefficient']}),encoding='utf-8')
