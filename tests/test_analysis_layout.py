import json
from streamlit.testing.v1 import AppTest


def analysis_layout_app(directory, loaded=True, multiple=False, multiple_xml=False):
    from pathlib import Path
    from types import SimpleNamespace as NS
    from unittest.mock import patch
    import numpy as np
    import streamlit as st
    from pyteck.respecth import analysis_ui as ui

    class Running:
        def poll(self): return None

    st.session_state['analysis_directory']=directory
    st.session_state['analysis_process']=Running()
    st.session_state['analysis_mode']='仅 ROP'
    case=NS(id='case1',experiment_id='set1',group_id='g1',point_indices=[0],
            condition=NS(scan_name='temperature',scan_value=1000.,temperature=1000.,pressure=101325.),
            mechanism=NS(id='mech1',species=['OH'],provenance={}),kind='pfr',role='scoring',config={},targets=[{'key':'oh','species':'OH','quantity':'composition'}])
    result=NS(case_id='case1',history_path='unused',predictions={'OH':0.1})
    cases=[case];results=[result]
    if multiple:
        from copy import deepcopy
        second=deepcopy(case);second.id='case2';second.mechanism.id='mech2'
        second.condition.scan_value=1100.;second.condition.temperature=1100.
        second_result=deepcopy(result);second_result.case_id='case2'
        cases.append(second);results.append(second_result)
    experiments=[NS(id='set1',path='pw_phi2.xml' if multiple_xml else 'set1.xml')]
    if multiple_xml:
        second.experiment_id='set2'
        second.condition.scan_value=1000.
        second.condition.temperature=1000.
        experiments.append(NS(id='set2',path='pw_phi3.xml'))
    if loaded:
        st.session_state['loaded_run']=({},experiments,cases,results)
    with patch.object(ui,'asdict',side_effect=vars), \
         patch.object(ui,'diagnostic_candidates',return_value=(cases,{},[])), \
         patch.object(ui,'history_coordinates',return_value=('time',np.array([0.,1.]))):
        ui.render_analysis_page()


def test_running_controls_share_start_panel_and_cancel(tmp_path):
    (tmp_path/'progress.json').write_text(json.dumps({'done':2,'total':5,'message':'积分中'}),encoding='utf-8')
    at=AppTest.from_function(analysis_layout_app,args=(str(tmp_path),),default_timeout=30).run()
    assert not at.exception
    start=next(b for b in at.button if b.key=='analysis_start')
    cancel=next(b for b in at.button if b.label=='取消工况分析')
    assert start.disabled
    # Only run controls and their live fragment belong to this bordered panel.
    panels=[b for b in at.main if b.type=='flex_container' and b.proto.flex_container.border]
    assert len(panels)==1
    assert panels[0].button[0].key=='analysis_start'
    assert panels[0].button[1].label=='取消工况分析'
    assert len(at.get('progress'))==1
    cancel.click().run()
    assert not at.exception
    assert (tmp_path/'CANCEL').exists()


def test_running_job_remains_cancellable_without_loaded_batch(tmp_path):
    (tmp_path/'progress.json').write_text('{"done":0,"total":5}',encoding='utf-8')
    at=AppTest.from_function(analysis_layout_app,args=(str(tmp_path),False),default_timeout=30).run()
    assert not at.exception
    assert any(b.label=='取消工况分析' for b in at.button)



def test_multiple_values_and_mechanisms_select_all_matching_cases(tmp_path):
    (tmp_path/'progress.json').write_text('{"done":0,"total":5}',encoding='utf-8')
    at=AppTest.from_function(analysis_layout_app,args=(str(tmp_path),True,True),default_timeout=30).run()
    assert not at.exception
    at.multiselect(key='analysis_values_multi').set_value([1000.,1100.]).run()
    at.multiselect(key='analysis_mechanisms_multi').set_value(['mech1','mech2']).run()
    assert not at.exception
    # Expanding filters must not silently select new cases.
    assert at.multiselect(key='analysis_cases_multi').value==['case1']
    at.multiselect(key='analysis_cases_multi').set_value(['case1','case2']).run()
    assert not at.exception
    assert at.multiselect(key='analysis_cases_multi').value==['case1','case2']
    assert at.multiselect(key='analysis_species_multi').value==['OH']


def test_entry_context_keeps_distinct_duplicate_points_and_rejects_stale_source():
    from types import SimpleNamespace as NS
    import pytest
    from pyteck.respecth.analysis_ui import entry_candidates
    def case(identity):
        return NS(id=identity, experiment_id='xml', group_id='g',
                  mechanism=NS(id='m'), condition=NS(scan_value=1000.))
    cases=[case('point1'), case('point2')]
    entry={'source':'batchA','case_ids':['point1','point2']}
    assert entry_candidates(entry,cases,'batchA')==cases
    with pytest.raises(ValueError,match='来源'):
        entry_candidates(entry,cases,'batchB')
    with pytest.raises(ValueError,match='失效'):
        entry_candidates(entry,cases[:1],'batchA')


def test_variable_values_identify_xml_and_select_equal_temperatures_independently(tmp_path):
    at=AppTest.from_function(analysis_layout_app,args=(str(tmp_path),True,True,True),default_timeout=30).run()
    assert not at.exception
    assert at.multiselect(key='analysis_values_multi').options==['温度 T (K) = 1000 K (pw_phi2)']
    at.multiselect(key='analysis_datasets_multi').set_value(['set1','set2']).run()
    assert not at.exception
    values=at.multiselect(key='analysis_values_multi')
    assert values.options==['温度 T (K) = 1000 K (pw_phi2)', '温度 T (K) = 1000 K (pw_phi3)']
    values.set_value([('set2',1000.)]).run()
    at.multiselect(key='analysis_mechanisms_multi').set_value(['mech2']).run()
    assert not at.exception
    assert at.multiselect(key='analysis_cases_multi').value==['case2']
    assert at.multiselect(key='analysis_mechanisms_multi').options==['mech2']
