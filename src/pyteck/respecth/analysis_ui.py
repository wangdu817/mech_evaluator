"""Compact case picker; diagnostics execute outside the Streamlit process."""
from dataclasses import asdict, replace
from pathlib import Path
import json
import os
import subprocess
import sys

import numpy as np
import streamlit as st

from .analysis import history_coordinates, analysis_identity
from .compact_storage import is_compact
from .atomic_io import atomic_json
from .evaluation import comparison_rows
from .gas_io import load_gas
from .runner import project_root,load_run
from .units import from_si


def changed_mechanism_inputs(cases):
    from .models import file_hash
    changed=[];seen=set()
    for case in cases:
        for item in case.mechanism.provenance.get('inputs',{}).values():
            identity=(item['path'],item['sha256'])
            if identity in seen: continue
            seen.add(identity)
            path=Path(item['path'])
            if path.exists() and file_hash(path)!=item['sha256']:
                changed.append(str(path))
    return changed


def diagnostic_candidates(experiments,cases,results,mechanism_id=None,experiment_id=None,include_grid=False):
    result_map={r.case_id:r for r in results}
    rows=comparison_rows(experiments,cases,results)
    deviations={}
    for row in rows:
        if row['residual'] is not None and row['experimental']:
            deviations[row['case_id']]=max(deviations.get(row['case_id'],0),abs(row['residual']/row['experimental']))
    valid=[c for c in cases if c.id in result_map and result_map[c.id].status=='success'
           and result_map[c.id].validation.get('passed') and Path(result_map[c.id].history_path).is_file()
           and (mechanism_id is None or c.mechanism.id==mechanism_id)
           and (experiment_id is None or c.experiment_id==experiment_id)
           and (include_grid or c.role=='scoring')]
    expanded=[]
    for case in valid:
        if case.kind not in {'profile','burner_profile'} or not any('coordinate' in t for t in case.targets):
            expanded.append(case)
            continue
        locations=sorted({(t['group_id'],t['coordinate']) for t in case.targets
                          if include_grid or t.get('role',case.role)=='scoring'})
        for group,coordinate in locations:
            selected=[t for t in case.targets if t['group_id']==group and t['coordinate']==coordinate]
            expanded.append(replace(case,group_id=group,
                condition=replace(case.condition,scan_value=coordinate),
                config={**case.config,'analysis_coordinate':coordinate},
                point_indices=sorted({p for t in selected for p in t['point_indices']}),
                targets=selected+[t for t in case.targets if t not in selected]))
    return sorted(expanded,key=lambda c:(-deviations.get(c.id,-1),c.condition.temperature or 0,c.id,c.condition.scan_value)),deviations,rows


def entry_candidates(entry, candidates, source):
    """Resolve an explicit handoff without substituting a different case."""
    if str(entry.get('source', '')) != str(source or ''):
        raise ValueError('结果来源已经变化，请返回结果明细重新选择工况。')
    requested = set(entry.get('case_ids', []))
    if not requested:
        raise ValueError('没有指定可分析工况，请返回结果明细重新选择。')
    selected = [c for c in candidates if c.id in requested
                and (not entry.get('experiment_ids') or c.experiment_id in entry['experiment_ids'])
                and (not entry.get('mechanism_ids') or c.mechanism.id in entry['mechanism_ids'])]
    coordinates = entry.get('selections', [])
    if coordinates:
        selected = [c for c in selected if any(c.id == point['case_id']
                    and c.group_id == point['group_id']
                    and c.condition.scan_value == point['scan_value'] for point in coordinates)]
    if coordinates and {(c.id, c.group_id, c.condition.scan_value) for c in selected} != {
            (p['case_id'], p['group_id'], p['scan_value']) for p in coordinates}:
        raise ValueError('所选剖面位置已失效，请返回明细重新选择。')
    if requested != {c.id for c in selected}:
        raise ValueError('所选工况已失效、未通过验证或引擎不支持分析；请返回明细重新选择。')
    if len(selected) > 32:
        raise ValueError('一次最多分析 32 个工况，请缩小选择范围。')
    return selected


def synchronize_analysis_source(state, source):
    """Discard selections tied to a previous batch, not the new explicit handoff."""
    previous = state.get('analysis_source_context')
    active = state.get('active_analysis_entry_context')
    changed = previous is not None and previous != source
    stale_entry = active is not None and active.get('source') != source
    if changed or stale_entry:
        for key in ('active_analysis_entry_context', 'analysis_library_open',
                    'analysis_datasets_multi', 'analysis_groups_multi', 'analysis_variable',
                    'analysis_values_multi', 'analysis_mechanisms_multi', 'analysis_cases_multi',
                    'analysis_cases_context', 'analysis_location_context', 'analysis_auto_selection',
                    'analysis_cache_plan_signature', 'analysis_cache_plan', 'analysis_load_notice'):
            state.pop(key, None)
    state['analysis_source_context'] = source


def measurement_display(rows, datasets=None):
    displayed=[]
    for row in rows:
        values={'机理':row.get('mechanism','未记录'),
                'XML':(datasets or {}).get(row.get('experiment_id'),row.get('experiment_id','未记录')),
                'dataGroup':row.get('group_id','未记录'),
                '工况 ID':row.get('case_id','未记录'),
                '温度 (K)':row.get('temperature')}
        values.update({key:row[key] for key in ['species','quantity','instrument','units','status']})
        for key in ('experimental','predicted','residual'):
            values[key]=from_si(row[key],row['units']) if row[key] is not None else None
        displayed.append(values)
    return displayed


@st.fragment(run_every='3s')
def _analysis_poll():
    process=st.session_state.get('analysis_process')
    if process is None or process.poll() is not None:
        st.session_state['analysis_process']=None
        st.rerun()
    directory=Path(st.session_state['analysis_directory'])
    path=directory/'progress.json'
    data=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    st.info('工况分析运行中 · '+data.get('message','启动独立分析进程'))
    if 'total' in data: st.progress(min(data['done']/max(data['total'],1),1.))
    if st.button('取消工况分析'):
        (directory/'CANCEL').touch()
        st.caption('已请求取消；已提交结果保留。')


@st.fragment
def _analysis_status():
    directory=st.session_state.get('analysis_directory')
    if not directory: return
    process=st.session_state.get('analysis_process')
    if process is not None and process.poll() is None:
        _analysis_poll()
    elif process is not None and not (Path(directory)/'report.json').exists():
        st.error('分析进程未提交报告，请查看该目录的 analysis.log。')


@st.fragment
def _analysis_progress():
    directory=st.session_state.get('analysis_directory')
    if not directory: return
    process=st.session_state.get('analysis_process')
    if process is not None and process.poll() is None: return
    directory=Path(directory)
    report_path=directory/'report.json'
    if not report_path.exists(): return
    report=json.loads(report_path.read_text(encoding='utf-8'))
    st.subheader('查看已有分析')
    directories=report['analysis_directories'] if 'analysis_directories' in report else st.session_state.get('analysis_directories',[])
    if 'analysis_directories' in report or len(directories)>1:
        if 'analysis_directories' in report:
            st.caption(f"分析任务：{report['status']}，完成 {len(directories)}/{report['total']}；失败/取消 {sum(j['status']!='completed' for j in report['jobs'])}；未开始 {report['pending']}。")
            for job in report['jobs']:
                if job['status'] not in {'completed', 'cancelled'}:
                    reason=job.get('reason')
                    if not reason:
                        failed_report=Path(job['directory'])/'report.json'
                        if failed_report.exists():
                            reason=json.loads(failed_report.read_text(encoding='utf-8')).get('reason')
                    st.error(reason or '分析未完成，请查看分析日志。')
                    st.caption(f"日志：{Path(job['directory'])/'analysis.log'}")
        from .analysis_comparison_ui import render_combined_analysis
        render_combined_analysis(directories)
        return
    st.caption(f"已保存分析：{report['case']['mechanism']['id']} · {report['case']['id'][:12]}；{directory}")
    if report['status']!='completed': st.warning(f"分析状态 {report['status']}：{report.get('reason','')}")
    from .analysis_comparison_ui import render_combined_analysis
    render_combined_analysis([directory])
    rop=report.get('rop',{})
    if rop.get('aggregation')=='domain_integral':
        st.caption('全域 ROP 按时间或空间坐标积分，单位见结果表。')
        if not rop['quadrature']['passed']: st.warning('ROP 积分网格复核未通过，排名尚未验证。')
    sensitivity=report.get('sensitivity',{})
    if sensitivity:
        st.caption('S=(1/y₀)·∂y/∂ln(m)。正值表示加快反应使目标量增大，负值表示减小。近零目标只报告绝对导数。')
        if sensitivity.get('is_ignition_delay_proxy'): st.caption('温度敏感性是固定时刻的着火诊断代理，不是着火延迟敏感性系数。')
        st.caption('计算方法：'+sensitivity['method'])
        st.caption(f"已分析 {len(sensitivity['reaction_indices'])} 条反应；没有保存的反应不能认定不重要。")
    from .ui_artifacts import deferred_archive
    files=[path for path in directory.rglob('*') if path.is_file() and path.suffix in {'.json','.csv','.png','.pdf','.svg','.h5'}
           and '.previews' not in path.parts and ('views' in path.parts or path.parent==directory)]
    st.download_button('下载工况分析（CSV、JSON、图表、全物种 HDF5）',deferred_archive(directory,files),
        'case-analysis.zip','application/zip',on_click='ignore')



@st.fragment
def render_analysis_page():
    if st.session_state.get('analysis_load_notice'):
        st.success(st.session_state['analysis_load_notice'])
    loaded=st.session_state.get('loaded_run')
    if loaded:
        synchronize_analysis_source(st.session_state, st.session_state.get('loaded_output'))
    if st.session_state.get('analysis_entry_context') is not None:
        st.session_state.pop('analysis_library_open', None)
    if st.session_state.get('analysis_library_open'):
        if st.button('配置新的工况分析'):
            st.session_state.pop('analysis_library_open', None)
            st.rerun()
        _analysis_status()
        _analysis_progress()
        return
    if not loaded:
        st.info('先载入已有结果，再选择偏差工况。')
        _analysis_status()
        _analysis_progress()
        return
    manifest,experiments,cases,results=loaded
    from .analysis_support import analysis_backend
    if any(analysis_backend(c) != 'cantera' for c in cases):
        st.info('Chemkin 分析使用原生速率和敏感性。模型、原生输出或参数不支持时会明确报告原因，不切换求解器。')
    def multi(label,options,key,default=None,format_func=str,max_selections=None):
        if key in st.session_state:
            previous=st.session_state[key]
            retained=[v for v in previous if v in options]
            # Do not mark an unchanged widget value as a server-side write:
            # it can override the browser's newly submitted multi-selection.
            if retained!=previous:
                st.session_state[key]=retained
        return st.multiselect(label,options,default=None if key in st.session_state else (options[:1] if default is None else default),
            format_func=format_func,key=key,max_selections=max_selections,persist_state="session")
    def fallback(message):
        st.info(message);_analysis_status();_analysis_progress()
    datasets={e.id:Path(e.path).name for e in experiments}
    entry = st.session_state.pop('analysis_entry_context', None)
    if entry is not None:
        st.session_state['active_analysis_entry_context'] = entry
        st.session_state.pop('analysis_cases_context', None)
        st.session_state.pop('analysis_cases_multi', None)
    entry = st.session_state.get('active_analysis_entry_context')
    if entry:
        if st.button('调整工况选择'):
            st.session_state.pop('active_analysis_entry_context', None)
            st.session_state.pop('analysis_cases_context', None)
            st.rerun()
        valid, deviations, rows = diagnostic_candidates(experiments, cases, results, include_grid=True)
        try:
            valid = entry_candidates(entry, valid, st.session_state.get('loaded_output'))
        except ValueError as error:
            st.error(str(error))
            _analysis_status()
            return
        st.caption(f'已从结果明细带入 {len(valid)} 个精确工况。')
    else:
        selected_datasets=multi('实验 set / mix（可多选）',list(datasets),'analysis_datasets_multi',format_func=datasets.get,max_selections=6)
        include_grid=st.checkbox('包含绘图加密工况',key='analysis_grid',persist_state="session")
        valid,deviations,rows=diagnostic_candidates(experiments,cases,results,include_grid=include_grid)
        valid=[c for c in valid if c.experiment_id in selected_datasets]
        if not valid: fallback('所选 set / mix 没有完整且通过验证的成功工况。');return
        groups=sorted({c.group_id for c in valid})
        selected_groups=multi('工况族 / dataGroup（可多选）',groups,'analysis_groups_multi',default=groups) if len(groups)>1 else groups
        valid=[c for c in valid if c.group_id in selected_groups]
        if not valid: fallback('请选择工况族。');return
        scan_labels={'temperature':'温度 T (K)','pressure':'压力 P (Pa)',
            'time':'时间 t (s)', 'distance':'燃烧器轴向位置 z (m)',
            'equivalence ratio':'当量比 phi','residence time':'停留时间 tau (s)'}
        variable=st.selectbox('扫描变量',sorted({c.condition.scan_name for c in valid}),format_func=lambda v:scan_labels.get(v,v),key='analysis_variable',persist_state="session")
        valid=[c for c in valid if c.condition.scan_name==variable]
        scoped_values=len({c.experiment_id for c in valid})>1
        value_key=lambda c: (c.experiment_id,c.condition.scan_value) if scoped_values else c.condition.scan_value
        values=sorted({value_key(c) for c in valid},key=lambda v:(v[1],v[0]) if scoped_values else (v,''))
        # Keep the XML identity in multi-dataset options: equal temperatures
        # in two experiments must remain independently selectable.
        previous=st.session_state.get('analysis_values_multi')
        if previous is not None and any(isinstance(p,tuple)!=scoped_values for p in previous):
            retained=[v for v in values if v in previous or
                      (scoped_values and v[1] in previous) or
                      (not scoped_values and any(isinstance(p,tuple) and p[1]==v for p in previous))]
            if retained!=previous:
                st.session_state['analysis_values_multi']=retained
        units={'temperature':'K','pressure':'Pa','time':'s','distance':'m','residence time':'s'}
        def value_label(option):
            value=option[1] if scoped_values else option
            sources=[option[0]] if scoped_values else sorted({c.experiment_id for c in valid if c.condition.scan_value==value})
            names=[Path(datasets.get(identity,identity)).stem for identity in sources]
            unit=units.get(variable,'')
            return f"{scan_labels.get(variable,variable)} = {value:.7g}{' '+unit if unit else ''} ({', '.join(names)})"
        value_labels={option:value_label(option) for option in values}
        selected_values=multi('具体变量值（可多选）',values,'analysis_values_multi',
            format_func=value_labels.get,max_selections=8)
        valid=[c for c in valid if value_key(c) in selected_values]
        mechanisms=sorted({c.mechanism.id for c in valid})
        selected_mechanisms=multi('分析机理（可多选）',mechanisms,'analysis_mechanisms_multi',max_selections=8)
        valid=[c for c in valid if c.mechanism.id in selected_mechanisms]
        if not valid: fallback('请选择变量值和机理。');return
    by_id={(f'{c.id}@{c.group_id}@{c.condition.scan_value!r}' if 'analysis_coordinate' in c.config else c.id):c for c in valid}
    def label(identity):
        c=by_id[identity];point=','.join(str(p+1) for p in c.point_indices) or '加密点'
        return f"{datasets[c.experiment_id]} / {c.mechanism.id} / {c.group_id} / 点 {point} / T={c.condition.temperature:g} K / {identity[:8]}"
    context=tuple(by_id)
    if st.session_state.get('analysis_cases_context')!=context:
        # Keep explicitly selected cases when broadening a filter. If the new
        # scope excludes every prior case (for example a different profile
        # coordinate), select its available cases instead of leaving a stale
        # cached plan for the previous coordinate on screen.
        previous=st.session_state.get('analysis_cases_multi')
        retained=[i for i in previous or [] if i in by_id]
        st.session_state.update(analysis_cases_context=context,
                                analysis_cases_multi=retained or list(by_id)[:32])
    all_case_ids=list(by_id)
    if len(all_case_ids) > 20:
        # A large native multiselect reopens at the top after each Streamlit
        # rerun. Use a checkbox table for large lists so the browser keeps its
        # row viewport and selection is edited in place.
        import pandas as pd
        selected_set=set(st.session_state.get('analysis_cases_multi', all_case_ids[:32]))
        table=pd.DataFrame([{'已选': i in selected_set, '工况': label(i), 'case_id': i} for i in all_case_ids])
        edited=st.data_editor(table, hide_index=True, width='stretch', key='analysis_cases_table',
                              column_config={'已选': st.column_config.CheckboxColumn('已选'),
                                             'case_id': st.column_config.TextColumn('case_id', disabled=True)},
                              disabled=['工况','case_id'], height=420)
        selected_ids=[str(v) for v, checked in zip(edited['case_id'], edited['已选']) if checked][:32]
        st.session_state['analysis_cases_multi']=selected_ids
    else:
        selected_ids=multi('匹配工况（可多选，保留重复点）',all_case_ids,'analysis_cases_multi',
            default=list(by_id)[:32],format_func=label,max_selections=32)
    selected_cases=[by_id[i] for i in selected_ids]
    if not selected_cases: fallback('请选择至少一个匹配工况。');return
    result_map={r.case_id:r for r in results}
    comparisons=[r for r in rows if any(r['case_id']==c.id and
        ('analysis_coordinate' not in c.config or (r['group_id']==c.group_id and r['scan_value']==c.condition.scan_value))
        for c in selected_cases)]
    st.dataframe(measurement_display(comparisons,datasets),hide_index=True,width='stretch')
    st.caption(f'已选 {len(selected_cases)} 个工况')
    with st.expander('工况、模型和原始身份'):
        st.json([{'case_id':c.id,'condition':asdict(c.condition),'model':c.config,'mechanism':c.mechanism.id} for c in selected_cases])
    st.subheader('计算设置')
    mode=st.radio('分析内容',['仅敏感性','仅 ROP','敏感性与 ROP'],horizontal=True,key='analysis_mode',persist_state="session")
    rop_enabled=mode!='仅敏感性';sensitivity=mode!='仅 ROP'
    if sensitivity and any(c.kind=='burner_profile' for c in selected_cases):
        st.info('平焰物种伴随敏感性尚未实现；当前可绘制轴向物种分布，或选择“仅 ROP”分析局部反应速率。')
        return
    temperature_only=sensitivity and not rop_enabled and all(c.kind=='ignition' for c in selected_cases)
    species_names=sorted({name for c in selected_cases for name in c.mechanism.species})
    selected_species=[] if temperature_only else multi('分析物种（可多选，采用机理物种名称）',species_names,'analysis_species_multi',
        default=[next((t['species'] for c in selected_cases for t in c.targets if t.get('species') in species_names),'OH' if 'OH' in species_names else species_names[0])],max_selections=4)
    if any(c.kind=='ignition' for c in selected_cases):
        st.info('点火敏感性目标：Temperature（温度）。默认在各工况的模拟着火延迟时刻计算；这是固定时刻温度敏感性代理，不是着火延迟的导数。')
    rop_mode='default'
    if rop_enabled:
        rop_mode=st.radio('ROP 分析方式',['default','integral','point'],format_func=lambda v:{'default':'按反应器默认','integral':'全域积分','point':'指定点'}[v],key='analysis_rop_mode',persist_state='session')
    changed_inputs=changed_mechanism_inputs(selected_cases)
    use_frozen=False
    if changed_inputs:
        frozen_context=(st.session_state.get('loaded_output'),tuple(changed_inputs),tuple(c.id for c in selected_cases))
        if st.session_state.get('analysis_frozen_context')!=frozen_context:
            st.session_state.update(analysis_frozen_context=frozen_context,analysis_use_frozen=False)
        st.warning('原始机理输入已与本批次计算时不同：'+'；'.join(changed_inputs))
        use_frozen=st.checkbox('使用该批次冻结机理分析（不使用已修改的原始INP）',
                              key='analysis_use_frozen',persist_state='session')
    top_n=15  # Display limits are controlled independently in the saved-analysis view.
    reaction_text='';floor=1e-20
    with st.expander('高级计算设置（反应范围与近零阈值）'):
        if sensitivity:
            st.session_state.setdefault('analysis_reactions','all')
            reaction_text=st.text_input('反应编号（从 1 开始，逗号分隔；全部请输入 all）',key='analysis_reactions',persist_state="session")
            st.caption('Cantera 原生矩阵支持切换展示物种；Chemkin 当前提取所选目标，未保存的物种不会补零。各机理的反应编号独立解释。'
                       if any(analysis_backend(c)=='chemkin' for c in selected_cases) else
                       '一次原生敏感性计算保存全部物种；多选展示物种不增加敏感性积分次数。各机理的反应编号独立解释。')
            if any(c.kind=='jsr' for c in selected_cases):
                st.caption('JSR 固定使用工况的首个观测目标检查敏感性稳态；切换展示物种不会改变该参考目标。其他物种显示同一稳态检查时刻的矩阵。')
            floor=st.number_input('近零目标阈值（目标 SI 单位）',min_value=1e-30,value=1e-20,format='%.2e',key='analysis_floor',persist_state="session")
    row_override=None;rop_coordinate=None;time_override=None
    if len(selected_cases)==1:
        chosen=selected_cases[0];chosen_result=result_map[chosen.id]
        try:
            kind,coordinates=history_coordinates(chosen,chosen_result)
            lo,hi=float(coordinates[0]),float(coordinates[-1])
            default=float(next(iter(chosen_result.predictions.values()))) if chosen.kind=='ignition' else hi
            default=min(max(default,lo),hi)
            context=(st.session_state.get('loaded_output'),chosen.id,chosen.group_id,chosen.condition.scan_value)
            if st.session_state.get('analysis_location_context')!=context:
                st.session_state.update(analysis_location_context=context,analysis_coordinate=default,analysis_time=default)
            integral=rop_mode=='integral' or (rop_mode=='default' and chosen.kind in {'pfr','flame','burner_profile'})
            if rop_enabled:
                def reset_rop():
                    st.session_state['analysis_coordinate']=default
                    st.session_state['analysis_rop_mode']='default'
                st.button('恢复 ROP 默认模式与位置',on_click=reset_rop)
                if not integral and hi>lo:
                    rop_coordinate=st.slider('ROP 分析位置 z (m)' if kind=='grid' else 'ROP 分析时间 t (s)',min_value=lo,max_value=hi,step=(hi-lo)/1000,format='%.7g',key='analysis_coordinate',persist_state='session')
                    row_override=int(np.argmin(abs(coordinates-rop_coordinate)))
                elif integral: st.caption(f'ROP 积分范围 {lo:.7g}–{hi:.7g} '+('m' if kind=='grid' else 's'))
            if sensitivity and chosen.kind=='ignition':
                time_override=st.number_input('温度敏感性分析时刻 (s)',min_value=1e-15,max_value=hi,format='%.7g',key='analysis_time',persist_state='session')
        except Exception as error: st.error(str(error))
    tasks=[];errors=[] if not changed_inputs or use_frozen else ['原始机理输入已修改，请明确选择冻结机理后分析：'+'；'.join(changed_inputs)]
    for c in selected_cases:
        r=result_map[c.id]
        missing=[name for name in selected_species if name not in c.mechanism.species] if rop_enabled or c.kind!='ignition' else []
        if missing: errors.append(f'{c.mechanism.id} 缺少物种：'+', '.join(missing));continue
        try:
            if sensitivity:
                if not reaction_text.strip(): raise ValueError('请填写有效反应编号或 all')
                gas=load_gas(c.mechanism.path,c.mechanism.phase)
                indices=list(range(gas.n_reactions)) if reaction_text.strip().lower()=='all' else list(dict.fromkeys(int(v.strip())-1 for v in reaction_text.split(',') if v.strip()))
                if not indices or any(i<0 or i>=gas.n_reactions for i in indices): raise ValueError('请填写有效反应编号或 all')
                del gas
            coordinate_kind,coordinates=history_coordinates(c,r)
            row=int(np.argmin(abs(coordinates-next(iter(r.predictions.values()))))) if c.kind=='ignition' else len(coordinates)-1
            if row_override is not None: row=row_override
            # Independent components can reuse separate earlier computations,
            # including either component of a previously combined report.
            components=([(None,True)] if sensitivity else []) + ([(name,False) for name in selected_species] if rop_enabled else [])
            for name,is_sensitivity in components:
                settings={'rop':not is_sensitivity,'species':name,'row':row,'top_n':top_n,'sensitivity':is_sensitivity,'zero_floor':floor}
                if not is_sensitivity:
                    settings['rop_mode']=('integral' if c.kind in {'pfr','flame','burner_profile'} else 'point') if rop_mode=='default' else rop_mode
                    if settings['rop_mode']=='point' and c.kind=='ignition': settings['rop_coordinate']=float(next(iter(r.predictions.values())))
                if rop_coordinate is not None and not is_sensitivity:
                    settings['rop_coordinate']=float(rop_coordinate)
                if use_frozen: settings['mechanism_source']='frozen'
                if settings['sensitivity']:
                    # Display species must not change numerical job identity or
                    # the JSR steady-state reference used by native_reactor.
                    target_key='temperature_at_fixed_time' if c.kind=='ignition' else c.targets[0]['key']
                    settings.update(target_key=target_key,reaction_indices=indices)
                    if c.kind=='ignition': settings['reference_time']=time_override if time_override is not None else float(next(iter(r.predictions.values())))
                tasks.append((c,r,settings))
        except Exception as error: errors.append(f'{c.mechanism.id} / {c.id[:8]}：{error}')
    for error in dict.fromkeys(errors):
        if sensitivity and not reaction_text.strip(): st.caption(error)
        else: st.error(error)
    process=st.session_state.get('analysis_process');busy=process is not None and process.poll() is None
    batch=st.session_state.get('worker');batch_busy=batch is not None and batch.is_alive()
    from .run_ownership import run_owner
    batch_busy=batch_busy or run_owner(st.session_state.get('output'))['active']
    with st.container(border=True):
        plan=[]
        if tasks and not errors and not busy:
            try:
                from .analysis_cache import reusable_directory, numeric_signature
                from .models import digest
                payloads=[{'case':asdict(c),'result':asdict(r),'settings':settings,
                           'source_run':st.session_state.get('loaded_output',''),
                           'comparison':[v for v in comparisons if v['case_id']==c.id]} for c,r,settings in tasks]
                from .analysis_cache import analysis_reports
                inventory=[(str(p),p.stat().st_mtime_ns,p.stat().st_size) for report in analysis_reports()
                           for p in (report,report.parent/'job.json',report.parent/'all_species_sensitivity.h5') if p.exists()]
                histories=[(r.history_path,Path(r.history_path).stat().st_mtime_ns,Path(r.history_path).stat().st_size) for _,r,_ in tasks]
                selection_signature=digest({'payloads':payloads,'histories':histories,'engine':numeric_signature()})
                signature=digest({'selection':selection_signature,'inventory':inventory})
                if st.session_state.get('analysis_cache_plan_signature')!=signature:
                    plan=[{'payload':payload,'cached':reusable_directory(payload,component='sensitivity' if payload['settings']['sensitivity'] else 'rop')}
                          for payload in payloads]
                    st.session_state.update(analysis_cache_plan_signature=signature,analysis_cache_plan=plan)
                else:
                    plan=st.session_state['analysis_cache_plan']
                cached=list(dict.fromkeys(str(item['cached']) for item in plan if item['cached']))
                hits=sum(bool(item['cached']) for item in plan)
                st.caption(f'当前分析任务 {len(plan)} 个：已有缓存 {hits} 个，需新计算 {len(plan)-hits} 个。')
                if (st.session_state.get('analysis_auto_selection')!=selection_signature
                        or (not st.session_state.get('analysis_directory') and cached)):
                    st.session_state['analysis_auto_selection']=selection_signature
                    st.session_state.update(analysis_directory=cached[0] if cached else '',analysis_directories=cached,
                        analysis_compare_mode='sensitivity' if sensitivity else 'rop')
                    display_species=['Temperature'] if sensitivity and all(c.kind=='ignition' for c in selected_cases) else selected_species.copy()
                    st.session_state['analysis_compare_species_'+('sensitivity' if sensitivity else 'rop')]=display_species
                    st.session_state['analysis_load_notice']=f'已自动载入 {hits} 个匹配分析任务的缓存；无需重新积分。' if hits else ''
                if hits:
                    st.success(f'已自动载入匹配缓存（{hits}/{len(plan)}）；可直接查看下方图表。')
            except Exception as error:
                st.error(f'分析缓存检查失败：{error}')
        missing_count = sum(not item['cached'] for item in plan)
        if plan and not missing_count:
            st.info('已有结果，可直接查看下方分析；无需重新积分。')
        start_label='分析正在运行' if busy else f'计算缺失分析（{missing_count} 项）'
        if st.button(start_label, key='analysis_start', disabled=busy or batch_busy or bool(errors) or not tasks or (not selected_species and not temperature_only) or not plan or all(item['cached'] for item in plan)):
            try:
                jobs=[];directories=[]
                for c,r,settings in tasks:
                    payload={'case':asdict(c),'result':asdict(r),'settings':settings,
                        'source_run':st.session_state.get('loaded_output',''),'comparison':[v for v in comparisons if v['case_id']==c.id]}
                    from .analysis_cache import reusable_directory
                    reusable=reusable_directory(payload,component='sensitivity' if settings['sensitivity'] else 'rop')
                    from .project_storage import analysis_destination
                    # Keep filesystem names short: temporary session prefixes
                    # plus CHEMKIN conversion hashes can otherwise exceed the
                    # Windows/Cantera path limit. Full identities remain in the
                    # payload/cache checks; an occupied non-reusable path below
                    # always receives a fresh suffix rather than being trusted.
                    directory=reusable or analysis_destination(project_root(),st.session_state,'analysis',analysis_identity(c,r,settings)[:16])
                    if not reusable and (directory/'report.json').exists():
                        # Never trust or overwrite a report rejected by the
                        # provenance/matrix checks just because its folder matches.
                        import uuid
                        directory=directory.with_name(directory.name+'-'+uuid.uuid4().hex[:12])
                    directory.mkdir(parents=True,exist_ok=True);directories.append(str(directory))
                    if not reusable: atomic_json(directory/'job.json',payload)
                    jobs.append({'job':str(directory/'job.json'),'label':f'{datasets[c.experiment_id]} / {c.mechanism.id} / T={c.condition.temperature:g} K / {settings["species"] or "sensitivity"}'})
                st.session_state['analysis_directories']=[]
                if len(jobs)==1:
                    directory=Path(directories[0]);module='pyteck.respecth.analysis_job';job_path=directory/'job.json'
                    saved=json.loads((directory/'report.json').read_text(encoding='utf-8')) if (directory/'report.json').exists() else {}
                    if saved.get('status')=='completed':
                        st.session_state.update(analysis_directory=str(directory),analysis_process=None)
                        st.session_state['analysis_load_notice']='已载入相同设置的已有分析，无需重新计算。'
                        st.rerun()
                else:
                    from .models import digest
                    directory=analysis_destination(project_root(),st.session_state,'analysis-batches',digest(jobs)[:16])
                    directory.mkdir(parents=True,exist_ok=True);module='pyteck.respecth.analysis_batch_job';job_path=directory/'jobs.json'
                    atomic_json(job_path,{'jobs':jobs})
                    (directory/'report.json').unlink(missing_ok=True)
                (directory/'CANCEL').unlink(missing_ok=True)
                st.session_state['analysis_directory']=str(directory)
                with (directory/'analysis.log').open('wb') as log:
                    st.session_state['analysis_process']=subprocess.Popen([sys.executable,'-m',module,str(job_path)],cwd=project_root(),stdout=log,stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
                st.rerun()
            except Exception as error: st.error(str(error))
        _analysis_status()
    _analysis_progress()
