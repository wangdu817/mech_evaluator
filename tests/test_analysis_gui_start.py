"""Exercise real GUI job submission without launching an integration worker."""
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest


def analysis_start_app(directory, mode):
    from dataclasses import replace
    import json
    from pathlib import Path
    from types import SimpleNamespace as NS
    from unittest.mock import patch
    import numpy as np
    import streamlit as st
    from pyteck.respecth import analysis_ui as ui
    from pyteck.respecth import analysis_cache as cache
    from pyteck.respecth.models import Condition, SimulationCase, Mechanism, CaseResult

    root = Path(directory)
    history = root / 'history.h5'
    if not history.exists(): history.write_bytes(b'fixture history: coordinates are stubbed')
    mechanism_path = root / 'fixture.yaml'
    if not mechanism_path.exists(): mechanism_path.write_text('fixture mechanism; gas loading is stubbed', encoding='utf-8')
    mechanism = Mechanism('gas', str(mechanism_path), 'gas', 'sha', {}, ['H2', 'OH'], False)
    case = SimulationCase('case', 'set', 'g', [0], 'ignition',
                          Condition('temperature', 1100., 1100., 101325., {'H2': 2., 'O2': 1.}),
                          mechanism, {'time_end': .01},
                          [{'key': 'tau', 'quantity': 'ignition delay', 'species': None}])
    result = CaseResult(case.id, 'success', {'tau': .001}, history_path=str(history),
                        validation={'passed': True})
    st.session_state.setdefault('analysis_mode', mode)
    st.session_state.setdefault('analysis_reactions', '1')
    second=replace(case,id='case2',condition=replace(case.condition,scan_value=1200.,temperature=1200.))
    second_result=replace(result,case_id=second.id)
    st.session_state['loaded_run'] = ({}, [NS(id='set', path='fixture.xml')], [case,second], [result,second_result])
    st.session_state['loaded_output'] = str(root / 'batch')

    def submit(command, **kwargs):
        st.session_state['submitted_job'] = json.loads(Path(command[-1]).read_text(encoding='utf-8'))
        return NS(poll=lambda: None)

    with patch.object(ui, 'project_root', return_value=root), \
         patch.object(ui, 'diagnostic_candidates', return_value=([case,second], {}, [])), \
         patch.object(ui, 'history_coordinates', return_value=('time', np.array([0., .001, .01]))), \
         patch.object(ui, 'is_compact', return_value=False), \
         patch.object(ui, 'load_gas', return_value=NS(n_reactions=2)), \
         patch.object(ui, '_analysis_status'), patch.object(ui, '_analysis_progress'), \
         patch.object(cache, 'analysis_reports', side_effect=lambda:list((root/'results/analysis').glob('*/report.json'))), \
         patch.object(cache, 'numeric_signature', return_value='fixture'), \
         patch.object(cache, 'reusable_directory', return_value=None), \
         patch.object(ui.subprocess, 'Popen', side_effect=submit):
        ui.render_analysis_page()


@pytest.mark.parametrize('mode', ['仅 ROP', '仅敏感性'])
def test_uncached_rop_and_temperature_sensitivity_submit_jobs(tmp_path, mode):
    app = AppTest.from_function(analysis_start_app, args=(str(tmp_path), mode), default_timeout=30).run()
    assert not app.exception
    assert not app.error, [e.value for e in app.error]
    assert not app.button(key='analysis_start').disabled
    app.button(key='analysis_start').click().run()
    assert not app.exception
    assert not app.error, [e.value for e in app.error]
    settings = app.session_state['submitted_job']['settings']
    assert settings['rop'] is (mode == '仅 ROP')
    assert settings['sensitivity'] is (mode == '仅敏感性')
    if mode == '仅敏感性':
        assert settings['target_key'] == 'temperature_at_fixed_time'
        assert settings['reference_time'] == pytest.approx(.001)
        assert not any(w.key == 'analysis_species_multi' for w in app.multiselect)
    else:
        assert settings['species'] == 'OH'


def test_switching_results_releases_old_analysis_lock_but_keeps_new_explicit_handoff():
    from pyteck.respecth.analysis_ui import synchronize_analysis_source
    new = {'source': 'B', 'case_ids': ['same-id']}
    state = {'analysis_source_context': 'A',
             'active_analysis_entry_context': {'source': 'A', 'case_ids': ['same-id']},
             'analysis_entry_context': new, 'analysis_library_open': True,
             'analysis_cases_multi': ['same-id'], 'analysis_location_context': 'same-id',
             'analysis_cache_plan_signature': 'A-plan'}
    synchronize_analysis_source(state, 'B')
    assert state == {'analysis_source_context': 'B', 'analysis_entry_context': new}


def test_failed_report_stays_visible_after_inventory_changes(tmp_path):
    from types import SimpleNamespace as NS
    app = AppTest.from_function(analysis_start_app, args=(str(tmp_path), '仅 ROP'), default_timeout=30).run()
    app.button(key='analysis_start').click().run()
    directory=Path(app.session_state['analysis_directory'])
    payload=app.session_state['submitted_job']
    (directory/'report.json').write_text(json.dumps({'status':'failed','reason':'test failure',
        'case':payload['case'],'settings':payload['settings']}),encoding='utf-8')
    app.session_state['analysis_process']=NS(poll=lambda:1)
    app.run()
    assert not app.exception
    assert app.session_state['analysis_directory']==str(directory)
    assert not app.button(key='analysis_start').disabled


def test_temperature_multi_retains_new_value_without_reselecting_cases(tmp_path):
    app = AppTest.from_function(analysis_start_app, args=(str(tmp_path), '仅 ROP'), default_timeout=30).run()
    assert app.multiselect(key='analysis_values_multi').value==[1100.]
    assert app.multiselect(key='analysis_cases_multi').value==['case']
    app.multiselect(key='analysis_values_multi').set_value([1100.,1200.]).run()
    assert not app.exception
    assert app.multiselect(key='analysis_values_multi').value==[1100.,1200.]
    assert app.multiselect(key='analysis_cases_multi').value==['case']
    app.run()
    assert app.multiselect(key='analysis_values_multi').value==[1100.,1200.]
