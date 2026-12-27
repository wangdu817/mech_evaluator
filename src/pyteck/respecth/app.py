"""Local Streamlit research UI. Long calculations live outside rerun execution."""
from __future__ import annotations
from pathlib import Path
import json
import queue
import threading
import traceback
import os
import sys
import hashlib
from copy import deepcopy
from datetime import datetime, timezone
from collections import Counter

import streamlit as st
import yaml
import pandas as pd
import psutil
from pyteck.respecth.yaml_io import load_yaml

from pyteck.respecth import discover_experiments, RunConfig
from pyteck.respecth.runner import run_project, load_run
from pyteck.respecth.cases import dataset_config
from pyteck.respecth.selection_service import (
    ExperimentSelection, apply_selection, confirm_selection, edit_selection, export_runnable_yaml,
    import_v1_selection, mark_selection_pending, normalized_paths, precheck_selection, runnable_config,
    selection_is_applied, selection_precheck_valid, validate_dispatch_case_ids,
)
from pyteck.respecth.evaluation import evaluate_results
from pyteck.respecth.reporting import render_figures, export_results, summarize_run, export_run_summary, plot_availability
from pyteck.respecth.atomic_io import atomic_json
from pyteck.respecth.ui_summary import scope_summary, score_chart_rows, case_status_rows
from pyteck.respecth.ui_loading import load_results_into_session, show_result_load_notice
from pyteck.respecth.ui_feedback import show_action_notice, action_success, clear_action_notice
from pyteck.respecth.mechanism_intake import validate_mechanism_input
from pyteck.respecth.run_ownership import run_owner, restore_run_state, cancel_run


def _worker(config, events, cancellation, force_rerun=False, discard_previous=False,
            *, plan=None, input_signature=None):
    from pyteck.respecth.ui_state import precheck_signature
    scientific_config = config.to_dict()

    def report(n, total, identity, status):
        if status == 'cached' and plan is not None:
            # runner publishes its prepared and cache-accounted manifest before
            # creating the process pool. Check this actual dispatch boundary.
            output = Path(config.output)
            manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
            cases = [case['id'] for case in manifest['cases']]
            cached = {row['case_id'] for row in manifest['cache_hits']}
            candidates = [case['id'] for case in manifest['cases']
                          if not case['issues'] and case['id'] not in cached]
            duplicates = sorted(key for key, count in Counter(cases).items() if count > 1)
            outside = sorted(set(candidates) - set(plan.eligible_case_ids))
            changed = precheck_signature(scientific_config) != input_signature
            if changed or duplicates or outside or len(cases) != len(plan.case_ids):
                raise ValueError(f'派发与确认计划不符：输入已变={changed}；越界={outside}；重复={duplicates}')
            atomic_json(output / 'confirmed-plan.json', {
                'plan_id': plan.plan_id, 'case_ids': list(plan.case_ids),
                'eligible_case_ids': list(plan.eligible_case_ids), 'candidate_case_ids': candidates,
            })
        events.put(("progress", n, total, status, identity))

    try:
        manifest = run_project(config, report, cancellation, force_rerun=force_rerun,
                               discard_previous=discard_previous)
        events.put(("done", manifest["status"]))
    except FileExistsError as error:
        if error.filename and Path(error.filename).name=='run.lock':
            events.put(('error', '该结果目录已有任务正在运行，请刷新查看现有任务；未启动重复计算，也未修改已有结果。'))
        else:
            events.put(('error',traceback.format_exc()))
    except Exception:
        events.put(("error", traceback.format_exc()))


def _uploaded_file(upload, root):
    """Content-addressed local copies; upload names cannot escape the project."""
    if upload is None:
        return ''
    content = upload.getvalue()
    name = Path(upload.name.replace('\\', '/')).name
    destination = root / 'inputs' / 'uploads' / hashlib.sha256(content).hexdigest() / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        destination.write_bytes(content)
    return str(destination)


def _mechanism_picker(root, notice_slot=None):
    if 'pending_mechanisms' in st.session_state:
        st.session_state['mechanism_entries'] = st.session_state.pop('pending_mechanisms')
        st.session_state['mechanism_list_yaml'] = yaml.safe_dump(st.session_state['mechanism_entries'], allow_unicode=True, sort_keys=False)
    st.session_state.setdefault('mechanism_entries', [])
    st.session_state.setdefault('mechanism_list_yaml', '[]\n')
    st.subheader('添加反应机理')
    mode = st.radio('机理文件来源', ['选择本地文件', '填写文件路径', '上传文件'], horizontal=True, key='mechanism_source', persist_state="session")
    path = ''; thermo = ''; transport = ''
    if mode == '选择本地文件':
        directory = st.text_input('机理文件夹', str(root.parent / 'mech'), key='mechanism_folder', persist_state="session")
        try:
            folder = Path(directory)
            files = sorted(p.resolve() for p in folder.iterdir() if p.is_file() and p.suffix.lower() in {'.yaml', '.yml', '.inp'})
            if folder.resolve() == (root.parent/'mech').resolve():
                files += [p.resolve() for p in sorted((root/'results').glob('*/*cantera.yaml'))]
                files += [p.resolve() for p in sorted((root/'results').glob('*/inputs/*working.yaml'))]
            files = list(dict.fromkeys(files))
            options = [''] + [str(p) for p in files]
            path = st.selectbox('选择机理文件', options, format_func=lambda p: '请选择…' if not p else str(Path(p).relative_to(root)) if Path(p).is_relative_to(root) else Path(p).name, key='mechanism_file', persist_state="session")
            if path and Path(path).suffix.lower() == '.inp':
                support = sorted(str(p.resolve()) for p in folder.iterdir() if p.is_file() and p.suffix.lower() in {'.dat','.txt','.therm','.tran'})
                chosen_thermo = st.selectbox('选择热力学文件', ['']+support, format_func=lambda p: '请选择…' if not p else Path(p).name)
                thermo = st.text_input('热力学文件路径（可选其他目录）', key='mechanism_thermo_'+path, persist_state="session").strip().strip('"') or chosen_thermo
                chosen_transport = st.selectbox('选择输运文件（可选）', ['']+support, format_func=lambda p: '不使用输运文件' if not p else Path(p).name)
                transport = st.text_input('输运文件路径（可选）', key='mechanism_transport_'+path, persist_state="session").strip().strip('"') or chosen_transport
        except OSError as exc:
            st.error(f'无法读取机理文件夹：{exc}')
    elif mode == '填写文件路径':
        path = st.text_input('机理文件路径', key='mechanism_path', persist_state="session").strip().strip('"')
        if path and Path(path).suffix.lower()=='.inp':
            thermo=st.text_input('热力学文件路径', key='manual_thermo', persist_state="session").strip().strip('"')
            transport=st.text_input('输运文件路径（可选）', key='manual_transport', persist_state="session").strip().strip('"')
    else:
        upload=st.file_uploader('上传机理文件', type=['yaml','yml','inp'], key='upload_mechanism')
        path=_uploaded_file(upload,root)
        if path and Path(path).suffix.lower()=='.inp':
            thermo=_uploaded_file(st.file_uploader('上传配套热力学文件',type=['dat','txt','therm','inp'],key='upload_thermo'),root)
            transport=_uploaded_file(st.file_uploader('上传输运文件（可选）',type=['dat','txt','tran','inp'],key='upload_transport'),root)
        if path and (Path(path).suffix.lower() != '.inp' or thermo):
            upload_entry = {'id':Path(path).stem, 'path':path}
            if thermo: upload_entry['thermo'] = thermo
            if transport: upload_entry['transport'] = transport
            signature = json.dumps(upload_entry, sort_keys=True)
            if st.session_state.get('upload_validation_signature') != signature:
                st.session_state['upload_validation_signature'] = signature
                try:
                    with st.spinner('上传文件已齐全，正在转换并校验…'):
                        _, audit = validate_mechanism_input(upload_entry, root/'inputs'/'prepared-mechanisms')
                    st.session_state['upload_validation'] = audit
                except Exception as exc:
                    st.session_state['upload_validation'] = {'status':'failed','error':str(exc)}
            audit = st.session_state['upload_validation']
            if audit['status'] == 'success':
                st.success(f'上传机理转换与校验成功：{audit["species"]} 个物种，气相 {audit["phase"]}。填写名称后可添加到列表。')
                if audit.get('warnings'):
                    st.warning(f'Cantera 产生 {len(audit["warnings"])} 条加载警告，详见 {audit["record_path"]}')
            else:
                st.error(f'上传机理转换 / 校验失败，请检查配套文件：{audit["error"]}')
        elif path:
            st.info('请上传配套热力学文件；文件齐全后自动执行 Cantera 转换与校验。')
    name=st.text_input('机理名称（留空使用文件名）', key='mechanism_name', persist_state="session")
    with st.expander('气相与物种名称映射（可选）'):
        phase=st.text_input('气相名称（留空使用默认气相）',key='mechanism_phase', persist_state="session")
        aliases=st.text_area('物种别名（每行 实验名称=机理名称）','Ar=AR',key='mechanism_aliases', persist_state="session")
    if st.button('添加到机理列表',type='primary'):
        clear_action_notice(notice_slot)
        try:
            if not path or Path(path).suffix.lower() not in {'.inp','.yaml','.yml'} or not Path(path).is_file():
                raise ValueError('请选择存在的 YAML 或 CHEMKIN 机理文件。')
            if Path(path).suffix.lower()=='.inp' and not thermo:
                raise ValueError('CHEMKIN 必须选择配套热力学文件。')
            entry={'id':name.strip() or Path(path).stem,'path':str(Path(path).resolve())}
            if any(e['id']==entry['id'] for e in st.session_state['mechanism_entries']):
                raise ValueError('机理名称已存在，请填写不同名称。')
            for key,value in [('thermo',thermo),('transport',transport)]:
                if value:
                    if not Path(value).is_file():raise ValueError(f'配套文件不存在：{value}')
                    entry[key]=str(Path(value).resolve())
            if phase.strip():entry['phase']=phase.strip()
            mapping={}
            for line in aliases.splitlines():
                if not line.strip():continue
                if '=' not in line:raise ValueError('物种别名需要按 实验名称=机理名称 填写。')
                a,b=(s.strip() for s in line.split('=',1))
                if not a or not b or a in mapping:raise ValueError('物种别名为空或重复。')
                mapping[a]=b
            entry['species_map']=mapping
            with st.spinner('正在转换并校验机理（Cantera 严格检查）…'):
                prepared, audit = validate_mechanism_input(entry, root/'inputs'/'prepared-mechanisms')
            if audit['warnings']:
                st.warning(f'Cantera 可加载，但产生 {len(audit["warnings"])} 条警告；请查看校验记录：{audit["record_path"]}')
            st.session_state['mechanism_entries'] += [entry]
            st.session_state['mechanism_list_yaml']=yaml.safe_dump(st.session_state['mechanism_entries'],allow_unicode=True,sort_keys=False)
            action_success(f'机理转换与校验成功，已添加 {entry["id"]}：气相 {prepared.phase}，{len(prepared.species)} 个物种；输运数据{"可用" if prepared.transport else "不可用（火焰计算受阻）"}。工作 YAML：{prepared.path}。', notice_slot)
        except Exception as exc:
            st.error(f'机理未添加：转换或校验失败，请检查机理及配套文件。{exc}')
    entries=st.session_state['mechanism_entries']
    st.caption(f'已选择 {len(entries)} 个机理')
    if entries:
        st.dataframe([{'名称':e['id'],'机理文件':e['path'],'热力学':e.get('thermo','内置于 YAML'),'输运':e.get('transport','未提供独立文件')} for e in entries],hide_index=True,width='stretch')
        remove=st.multiselect('移除已选机理',[e['id'] for e in entries],key='mechanisms_remove', persist_state="session")
        if st.button('移除选中机理',disabled=not remove):
            st.session_state['pending_mechanisms']=[e for e in entries if e['id'] not in remove]
            action_success(f'已从当前选择中移除 {len(remove)} 个机理，原机理文件保留。')
            st.rerun()
    with st.expander('高级：编辑机理列表 YAML'):
        mechanism_text=st.text_area('机理列表',key='mechanism_list_yaml',height=180, persist_state="session")
        if st.button('应用高级机理列表'):
            clear_action_notice(notice_slot)
            try:
                values=load_yaml(mechanism_text)
                if not isinstance(values,list) or any(not isinstance(e,dict) or not e.get('id') or not e.get('path') for e in values):
                    raise ValueError('需要机理列表，每个条目包含 id 和 path。')
                if len({e['id'] for e in values})!=len(values):raise ValueError('机理名称重复。')
                with st.spinner('正在转换并校验机理列表…'):
                    for entry in values:
                        validate_mechanism_input(entry, root/'inputs'/'prepared-mechanisms')
                st.session_state['pending_mechanisms']=values
                action_success(f'机理列表已载入并通过 Cantera 校验：{len(values)} 个机理。')
                st.rerun()
            except Exception as exc:st.error(str(exc))
    return mechanism_text


def _loaded_scope(manifest):
    current = st.session_state.get('selection_editing')
    selector = current['selector'] if current and not st.session_state.get('selection_unknown') else None
    if selector is None:
        scope = scope_summary(manifest, None, None)
    else:
        scope = scope_summary(manifest, {'datasets': selector['table'] + selector['manual']},
                              selector['mechanism_ids'])
    st.info(f"当前载入：{scope['xml_count']} 份 XML、{len(manifest['cases'])} 个工况；"
            f"机理：{', '.join(scope['mechanisms'])}。")
    if scope['missing_xml'] or scope['missing_mechanisms']:
        st.warning('当前选择中未载入的机理：' + ('、'.join(scope['missing_mechanisms']) or '无'))
        st.write('当前选择中未载入的 XML', scope['missing_xml'])
    if scope['extra_xml'] or scope['extra_mechanisms']:
        st.info('历史结果额外显示的机理：' + ('、'.join(scope['extra_mechanisms']) or '无'))
        st.write('历史结果额外显示的 XML', scope['extra_xml'])
    with st.expander('已载入机理各自的数据范围'):
        st.dataframe([{'机理': mechanism,
                       'XML 数': len({c['experiment_id'] for c in manifest['cases'] if c['mechanism']['id'] == mechanism}),
                       '工况数': sum(c['mechanism']['id'] == mechanism for c in manifest['cases'])}
                      for mechanism in scope['mechanisms']], hide_index=True, width='stretch')


def _score_definitions():
    st.subheader('分数怎么读')
    st.markdown('**误差分数越低越好，理想值为 0；覆盖率越高越好。D 的绝对值越接近 0 越好。**')
    st.dataframe([
        {'指标': '点火 E', '定义': 'mean([ln(τ模拟/τ实验) / s]²)', '方向': '越低越好，0 为无偏差'},
        {'指标': '点火 D', '定义': 'mean(ln(τ模拟/τ实验) / s)', '方向': '接近 0 好；正值：模拟延迟偏长；负值：偏短'},
        {'指标': 'RMSE', '定义': 'sqrt(mean((模拟 − 实验)²))，保留量纲', '方向': '越低越好；不同单位不能直接比较'},
        {'指标': 'NRMSE', '定义': 'RMSE / max|实验值|', '方向': '越低越好；0.1 表示 RMSE 为实验最大值的 10%'},
        {'指标': '扩展组合指标 / score', '定义': '各类型平均 E 或 NRMSE² 的加权平均', '方向': '越低越好；只在相同数据、尺度和权重下比较'},
        {'指标': '评分覆盖率 / coverage', '定义': '计算成功且预测有效的原始测量点 / 选定测量点', '方向': '越高越好；代表完整性，不代表准确度'},
    ], hide_index=True, width='stretch')
    with st.expander('经验尺度、权重与排名条件'):
        st.write('s 是点火实验 ln(τ) 拟合残差的经验尺度，下限 0.10；它不是 XML 中的测量标准差。XML 不确定度用于实验误差条。全零组分需要明确正尺度才计算 NRMSE。')
        st.write('默认先平均同物种多仪器评分，再对物种、数据集及实验类型等权汇总。实际类型贡献、type weights、species weights 和 experiment weights 在下方明细中保留。')
        st.write('正式总榜要求所有选定工况均成功、计算成功且评分尺度完整。共同成功集合用于局部诊断，排除未成功或缺失的测量点；不能据此宣称全库排名。')


def _score_charts(manifest, evaluation):
    coverage, scores, types = score_chart_rows(evaluation)
    st.subheader('结果概览')
    columns = st.columns(2)
    with columns[0]:
        st.write('评分覆盖率（越高越完整）')
        if coverage:
            st.bar_chart(pd.DataFrame(coverage), x='机理', y='评分覆盖率 (%)', color='机理', horizontal=True, height=240,
                         alt='各机理评分覆盖率，越高表示可评分测量点越完整')
    with columns[1]:
        st.write('工况完成状态（包含绘图加密工况）')
        statuses = case_status_rows(manifest)
        if statuses:
            st.bar_chart(pd.DataFrame(statuses), x='机理', y='工况数', color='状态', horizontal=True, height=240,
                         alt='各机理计算成功及失败、输入受阻和待完成工况分布')
    st.caption(f"以下误差图仅比较共同成功的 {evaluation['common_points']} 个原始测量点；"
               f"排除 {evaluation['excluded_points']} 个，属于局部诊断。覆盖率图仍以完整选定测量点为分母。")
    if scores:
        if any(not r['eligible'] for r in evaluation['common_success']['mechanisms']):
            st.caption('部分曲线没有可评分点或完整尺度；以下仅展示可评分曲线的诊断指标，不构成正式排名。')
        st.write('共同成功集合：扩展组合指标（越低越好）')
        st.bar_chart(pd.DataFrame(scores), x='机理', y='扩展组合指标（越低越好）', color='机理', horizontal=True, height=240,
                     alt='在相同共同成功测量点上比较各机理扩展组合误差，越低越好')
        st.write('共同成功集合：分类型误差（E 与 NRMSE² 定义不同）')
        panels = st.columns(2)
        for index, kind in enumerate(sorted({r['实验类型'] for r in types})):
            with panels[index % 2]:
                st.write(kind)
                st.bar_chart(pd.DataFrame([r for r in types if r['实验类型'] == kind]),
                             x='机理', y='类型误差（越低越好）', color='机理', horizontal=True,
                             height=240, alt=f'{kind} 各机理局部诊断误差，越低越好')
    else:
        st.info('没有尺度完整的共同成功集合，暂不绘制组合误差比较。')


class _Section:
    """Conditional page section without mounting inactive widgets."""
    def __init__(self, opened): self.open = opened
    def __enter__(self): return self
    def __exit__(self, *args): return False


def _go(page):
    state = st.session_state
    edit_page = state.get('pending_edit_page')
    if edit_page and page not in {edit_page, 'results', 'analysis'}:
        state['requested_navigation'] = page
        state['pending_main_page'] = edit_page
    else:
        state['pending_main_page'] = page


def _navigation_changed():
    state = st.session_state
    target = state['main_page']
    if target in {'results', 'analysis', state.get('pending_edit_page')}:
        state.pop('requested_navigation', None)
    elif state.get('pending_edit_page'):
        state['requested_navigation'] = target
        state['main_page'] = state['pending_edit_page']


def _resolve_navigation(action):
    from pyteck.respecth.ui_state import apply_config
    from pyteck.respecth.ui_task_controls import apply_task_settings
    state = st.session_state
    if action == 'stay':
        state.pop('requested_navigation', None)
        return
    root = Path(state['workspace_root'])
    scope = state.get('selection_editing')
    try:
        if action == 'apply':
            if state.get('pending_edit_page') == 'data':
                _apply_inputs(root)
            else:
                data = _config_data(state)
                if _advanced_pending(state):
                    data = RunConfig.from_dict(load_yaml(state['advanced_config_text']), root).to_dict()
                data = apply_task_settings(data, state.get('pending_task_settings', {}))
                apply_config(state, data)
        elif state.get('pending_edit_page') == 'data':
            applied = state.get('selection_applied')
            if applied:
                _restore_selection_widgets(state, applied)
                state['selection_editing'] = applied
            else:
                _restore_selection_widgets(state, {'config': _config_data(state),
                    'selector': {'table': [], 'manual': [], 'mechanism_ids': []}})
                state.pop('selection_editing', None)
                state['selection_bootstrapped'] = True
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as error:
        state['navigation_error'] = str(error)
        return
    state.pop('selection_edit_error', None)
    state.pop('data_scope_error', None)
    for key in ('task_numeric_context', 'task_numeric_edit', 'task_advanced_context',
                'task_pending_solver', 'grid_controls_source', 'ignition_policy_source',
                'pending_task_settings', 'pending_edit_page'):
        state.pop(key, None)
    state['advanced_config_text'] = state.get('config_text', '')
    state['advanced_config_baseline'] = state['advanced_config_text']
    _go(state.pop('requested_navigation'))


def _config_data(state):
    value = load_yaml(state.get('config_text', '')) or {}
    if not isinstance(value, dict):
        raise ValueError('配置必须是 YAML 对象。')
    return value


def _advanced_pending(state):
    baseline = state.get('advanced_config_baseline')
    return baseline is not None and state.get('advanced_config_text', baseline) != baseline


def _restore_selection_widgets(state, scope):
    config, selector = scope['config'], scope['selector']
    state.update(pending_input_datasets=selector['table'],
                 pending_input_extra='\n'.join(selector['manual']),
                 pending_input_run_ids=selector['mechanism_ids'],
                 pending_mechanisms=config.get('mechanisms', []),
                 input_run_options=[m['id'] for m in config.get('mechanisms', [])])
    state.pop('dataset_editor_baseline_key', None)


def _apply_inputs(root):
    state = st.session_state
    if 'selection_edit_error' in state and state.get('data_scope_error'):
        raise ValueError(state['data_scope_error'])
    scope = state['selection_editing']
    config = deepcopy(scope['config'])
    selection = ExperimentSelection.from_sources(scope['selector']['table'],
                                                  scope['selector']['manual'], root)
    for path in selection.paths:
        config.setdefault('dataset_configs', {}).setdefault(path, {'energy': 'off'})
    edit_selection(state, config, selection, scope['selector']['mechanism_ids'], root=root)
    apply_selection(state, root=root)
    state['config_text'] = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
    state['selection_ui_config_text'] = state['config_text']
    state['run_mechanism_ids'] = scope['selector']['mechanism_ids']
    state.pop('selection_unknown', None)
    state.pop('pending_edit_page', None)
    return selection


def _sync_applied_settings(state, data, root):
    """Bridge existing settings controls that publish through apply_config."""
    text = state.get('config_text', '')
    if state.get('selection_ui_config_text') == text:
        return
    state['selection_ui_config_text'] = text
    if state.get('selection_unknown'):
        return
    scope = state.get('selection_editing')
    if scope:
        applied = state.get('selection_applied')
        if applied and scope['selector'] == applied['selector']:
            selector = scope['selector']
            inputs = set(normalized_paths(data.get('datasets', []), root))
            sources = ExperimentSelection.from_sources(
                [path for path in selector['table'] if path in inputs],
                [path for path in selector['manual'] if path in inputs], root)
            ids = {entry['id'] for entry in data.get('mechanisms', [])}
            edit_selection(state, data, sources, ids.intersection(selector['mechanism_ids']), root=root)
            apply_selection(state, root=root)
            if state['selection_editing']['selector'] != selector or set(data.get('datasets', ())) != set(scope['config']['datasets']):
                _restore_selection_widgets(state, state['selection_editing'])
    elif not state.get('selection_bootstrapped') and data.get('datasets') and data.get('mechanisms'):
        # Legacy sessions stored input edits separately from the runnable YAML.
        # Recover both without interpreting the visible widgets as applied.
        paths = ExperimentSelection.from_sources(data['datasets'], (), root)
        draft = ExperimentSelection.from_sources(state.get('input_datasets', paths.table),
            state.get('input_extra', ''), state.get('data_root') or root)
        applied_ids = state.get('run_mechanism_ids', [entry['id'] for entry in data['mechanisms']])
        draft_ids = state.get('input_run_ids', applied_ids)
        applied_sources = draft if set(paths.paths) == set(draft.paths) else paths
        edit_selection(state, data, applied_sources, applied_ids, root=root)
        apply_selection(state, root=root)
        edit_selection(state, data, draft, draft_ids, root=root)
        _restore_selection_widgets(state, state['selection_editing'])
    if applied := state.get('selection_applied'):
        state['run_mechanism_ids'] = applied['selector']['mechanism_ids']


def _update_pending(state, data, root, page, *, error=None):
    from pyteck.respecth.ui_task_controls import pending_task_settings
    pending = pending_task_settings(state, data)
    state['pending_task_settings'] = pending
    if error or pending or _advanced_pending(state):
        mark_selection_pending(state, error or '请先应用或放弃任务设置中的编辑。')
        if not state.get('pending_edit_page'):
            state['pending_edit_page'] = ('data' if state.get('data_scope_error') else
                                          page if page in {'data', 'config', 'run'} else 'config')
    elif state.get('selection_editing') and not state.get('data_scope_error'):
        state.pop('selection_edit_error', None)
        if selection_is_applied(state, root=root):
            state.pop('pending_edit_page', None)
    editing = state.get('selection_editing')
    if (editing and (state.get('selection_applied') or any(editing['selector'].values()))
            and not selection_is_applied(state, root=root) and 'pending_edit_page' not in state):
        state['pending_edit_page'] = 'data'



def _controlled_controls(root):
    """Streamlit adapter for the same workspace methods used by the CLI."""
    from pyteck.respecth.models import digest
    from pyteck.respecth.workspace_entry import check_config, connect, open_result, result_ref, submit, write

    def invalidate():
        st.session_state.pop("l2_plan", None)
        st.session_state.pop("l2_confirmed", None)

    try:
        client = connect(root, start=True)
        state = client.snapshot()["state"]
        project = state["current_project"]
        st.caption(f"工作区 {client.identity.path.name} · L2")
        if project:
            st.caption(f"{project['name']} · {project['logical_revision']}")
        project_id = project["project_id"] if project else None
        config_text = st.text_area("任务配置 YAML", key="l2_config", on_change=invalidate)
        simulation = st.text_input("模拟标识", "streamlit", key="l2_simulation", on_change=invalidate)
        operation = st.selectbox("运行策略", ["start", "resume", "retry_failed", "recompute"],
                                 key="l2_operation", on_change=invalidate)
        source = None
        if operation in {"resume", "retry_failed"}:
            source = {key: st.text_input(label, key="l2_source_" + key, on_change=invalidate)
                      for key, label in (("run_id", "来源运行"), ("attempt_id", "来源尝试"))}
        if st.button("检查任务条件", disabled=not bool(config_text)):
            config = RunConfig.from_dict(load_yaml(config_text), root)
            plan = check_config(client, config, simulation_id=simulation, project_id=project_id,
                                operation=operation, source_ref=source)
            st.session_state["l2_plan"] = plan
            st.session_state["l2_intent"] = digest([plan["plan_id"], st.session_state.get("l2_intent")])
        plan = st.session_state.get("l2_plan")
        if plan and plan["project_id"] == project_id:
            st.json(plan["totals"])
            confirmed = st.checkbox("确认冻结计划", key="l2_confirmed")
            if st.button("提交运行", disabled=not confirmed):
                st.session_state["l2_attempt"] = submit(client, plan, source_ref=source,
                                                         key=st.session_state["l2_intent"])
            name = st.text_input("项目名称", value=project["name"] if project else "")
            if st.button("保存项目", disabled=not bool(name)):
                saved = write(client, "project.save", project_id=project_id, simulation_id=simulation,
                              expected_revision=project["logical_revision"] if project else None,
                              payload={"draft_ref": plan["draft_ref"], "name": name})
                invalidate()
                st.success(f"已保存 {saved['logical_revision']}")
        if st.button("刷新工作区"):
            st.rerun()
        for attempt in state["active_attempts"]:
            st.write(attempt)
            details = client.call("attempt.status", run_id=attempt["run_id"], attempt_id=attempt["attempt_id"])
            for task in details["active_tasks"]:
                if task["task_id"] and st.button(f'跳过 {task["case_id"][:12]}', key="l2_skip_" + task["task_id"]):
                    write(client, "attempt.skip", run_id=attempt["run_id"], attempt_id=attempt["attempt_id"],
                          payload={name: task[name] for name in ("task_id", "case_id")})
                    st.rerun()
            if st.button("取消尝试", key="l2_cancel_" + attempt["attempt_id"]):
                write(client, "attempt.cancel", run_id=attempt["run_id"], attempt_id=attempt["attempt_id"])
                st.rerun()
        if st.session_state.get("l2_attempt"):
            attempt = st.session_state["l2_attempt"]
            latest = client.call("attempt.status", run_id=attempt["run_id"], attempt_id=attempt["attempt_id"])
            st.write(latest)
        output = st.text_input("结果目录", key="l2_result_source")
        if st.button("打开结果", disabled=not bool(output)):
            st.session_state["l2_result"] = open_result(client, root / output)
        result = st.session_state.get("l2_result")
        if result:
            st.write(result)
            for method, label in (("score", "重新评分"), ("redraw", "重绘")):
                if st.button(label):
                    st.write(write(client, f"result.{method}", payload=result_ref(result)))
        if state["pending_reconciliation_count"]:
            st.warning("存在待对账派发，普通续跑不会重新求解这些工况。")
    except (OSError, ValueError, RuntimeError) as error:
        st.error(str(error))


def main():
    st.set_page_config(page_title="ReSpecTh 机理评估", layout="wide")
    st.title("ReSpecTh 机理评估与实验对比")
    from pyteck.respecth.workspace_access import managed_root
    selected = os.environ.get("PYTECK_WORKSPACE") or st.session_state.get("workspace_root")
    if selected and managed_root(selected):
        _controlled_controls(Path(selected).resolve())
        return
    from pyteck.respecth.ui_refresh import restore_refreshed_page, remember_current_tab
    restore_refreshed_page()
    if st.session_state.get('page_resume_notice'):
        st.success(st.session_state.pop('page_resume_notice'))
    from pyteck.respecth.ui_workspace import select_workspace
    root = select_workspace()
    from pyteck.respecth.ui_startup import render_workspace_home
    st.session_state['project_explicit_attachments'] = True
    render_workspace_home(root)
    if 'obsolete_cache_checked' not in st.session_state:
        from pyteck.respecth.cache_maintenance import cleanup_registered_obsolete
        maintenance=cleanup_registered_obsolete(root)
        st.session_state['obsolete_cache_checked']=True
        if not maintenance['blocked']:
            if maintenance['deleted']:
                st.session_state['cache_cleanup_notice']=f"已自动清理 {maintenance['deleted']} 个失效缓存文件，约 {maintenance['bytes']/2**20:.2f} MiB；计算结果保留。"
    if 'pending_saved_result_output' in st.session_state:
        st.session_state['saved_result_output'] = st.session_state.pop('pending_saved_result_output')
    from pyteck.respecth.ui_state import restore_session_into_streamlit, persist_session_from_streamlit
    restore_session_into_streamlit(root)
    if st.session_state.get('session_writer_conflict'):
        st.warning('正在确认此会话的浏览器占用。刷新留下的旧连接断开后会自动恢复；若确有其他标签页，请关闭该页。')
        @st.fragment(run_every='2s')
        def _retry_session_owner():
            from pyteck.respecth.ui_state import active_session_writer
            if not active_session_writer(root, st.session_state.get('session_workspace', ''),
                                         st.session_state.get('viewer_id')):
                st.rerun(scope='app')
        _retry_session_owner()
        if st.button('创建独立会话', key='conflict_new_session'):
            from pyteck.respecth.project_actions import new_work_session
            # This view has not acquired the other session's write lease.
            new_work_session(root, st.session_state)
            st.session_state.pop('session_writer_conflict', None)
            persist_session_from_streamlit(root)
            st.rerun()
        st.stop()
    from pyteck.respecth.project_storage import new_session
    if not st.session_state.get('session_workspace') or not Path(st.session_state['session_workspace']).is_dir():
        st.session_state['session_workspace']=str(new_session(root))
    workspace=Path(st.session_state['session_workspace'])
    remember_current_tab(root)
    from pyteck.respecth.ui_state import lease_heartbeat_fragment
    lease_heartbeat_fragment(root)
    session_output=str(workspace/('simulation' if workspace.parent.name!='sessions' or workspace.parent.parent.name=='.cache' else 'runs/main'))
    # A legacy active run remains attached; new computations use the session.
    old_output=st.session_state.get('output')
    if not old_output or not Path(old_output).resolve().is_relative_to(workspace):
        if not old_output or not run_owner(old_output)['active']:
            st.session_state['output']=session_output
    from pyteck.respecth.ui_projects import render_project_controls
    state = st.session_state
    config_error = None
    try:
        draft = _config_data(state)
        from pyteck.respecth.models import clean_obsolete_options
        cleaned = clean_obsolete_options(draft)
        if isinstance(cleaned.get('solver'), dict):
            cleaned['solver'].pop('verify', None)
        if cleaned != draft or (isinstance(draft.get('solver'), dict) and 'verify' in draft['solver']):
            state['config_text'] = yaml.safe_dump(cleaned, allow_unicode=True, sort_keys=False)
        draft = cleaned
        if any(not isinstance(draft.get(key, default), type(default))
               for key, default in (('datasets', []), ('mechanisms', []), ('solver', {}))):
            raise ValueError('实验、机理或求解器配置格式错误。')
        _sync_applied_settings(state, draft, root)
    except (AttributeError, KeyError, OSError, ValueError, TypeError, yaml.YAMLError) as error:
        draft, config_error = {}, f'配置解析失败：{error}'
        mark_selection_pending(state, config_error)
    for key in ('input_run_ids', 'input_datasets', 'input_extra'):
        pending = 'pending_' + key
        if pending in state:
            state[key] = state.pop(pending)
    render_project_controls(root)
    restore_page = st.session_state.get('pending_main_page', st.session_state.get('main_page', 'data'))
    if not st.session_state.get('result_view_restored') and restore_page in {'results', 'analysis'}:
        restore_output = st.session_state.get('loaded_output')
        if restore_output and not st.session_state.get('loaded_run'):
            try:
                from pyteck.respecth.ui_loading import load_restored_results_into_session
                load_restored_results_into_session(restore_output)
            except Exception as error:
                st.warning(f'上次结果未能恢复，请通过侧栏加载项目或在运行监控载入结果：{error}')
        st.session_state['result_view_restored'] = True
    if "pending_result_output" in st.session_state:
        pending = st.session_state.pop("pending_result_output")
        try:
            load_results_into_session(pending)
        except Exception as exc:
            st.error(f"载入失败：{exc}")
    from pyteck.respecth.ui_state import merge_inputs, apply_config, precheck_signature, semantic_signature
    from pyteck.respecth.ui_result_library import render_global_context
    with st.sidebar.expander('设置与诊断：运行环境'):
        from pyteck.respecth import reader as reader_module, cases as cases_module
        st.code(f'服务 PID：{os.getpid()}\nPython：{sys.executable}\n界面：{Path(__file__).resolve()}\nXML 读取：{reader_module.__file__}\n机理转换：{cases_module.__file__}', language='text')
    if st.session_state.get('state_restore_error'):
        st.warning('恢复信息读取失败：' + str(st.session_state['state_restore_error']))
    render_global_context()
    show_result_load_notice()
    notice_slot = show_action_notice()
    if st.session_state.get("input_load_notice"):
        st.success(st.session_state["input_load_notice"])
    config_text = state.get('config_text', '')
    pages = {'data':'项目与数据','config':'任务配置','run':'运行监控','results':'结果与图表','analysis':'工况分析'}
    legacy = {'1 数据与机理':'data','2 条件检查':'config','3 运行任务':'run','4 误差与覆盖率':'results','5 图表与导出':'results','工况分析':'analysis'}
    current = st.session_state.pop('pending_main_page', st.session_state.get('main_page', 'data'))
    st.session_state['main_page'] = legacy.get(current, current) if current in pages or current in legacy else 'data'
    page = st.sidebar.radio('工作区', list(pages), format_func=pages.get, key='main_page', persist_state='session', on_change=_navigation_changed)
    st.session_state['previous_workspace'] = page
    if st.session_state.get('requested_navigation'):
        st.warning('当前有未应用编辑，请先选择处理方式。')
        if st.button('查看已保存结果', key='pending_read_results'):
            state.pop('requested_navigation', None)
            _go('results')
            st.rerun()
        st.button('应用并继续', on_click=_resolve_navigation, args=('apply',))
        st.button('放弃编辑并继续', on_click=_resolve_navigation, args=('discard',))
        st.button('留在当前页', on_click=_resolve_navigation, args=('stay',))
        if st.session_state.get('navigation_error'):
            st.error(st.session_state.pop('navigation_error'))
        persist_session_from_streamlit(root)
        st.stop()
    if config_error and page in {'data', 'config', 'run'}:
        st.warning(config_error)
    if state.get('selection_unknown'):
        st.warning('历史选择未知。请在“项目与数据”重新选择 XML 和机理并应用。')
    view = st.segmented_control('结果视图',['figures','overview','details'],default='figures',format_func=lambda v:{'overview':'结果概览','figures':'图表','details':'明细'}[v],key='result_view',persist_state='session') if page=='results' else None
    tabs = [_Section(page=='data'),_Section(page=='config'),_Section(page=='run'),_Section(page=='results' and view!='figures'),_Section(page=='results' and view=='figures'),_Section(page=='analysis')]
    if not tabs[2].open:
        # A terminal progress manifest duplicates the loaded result library;
        # only the run page needs it, and can reload it on demand.
        for key in ('progress_manifest','progress_manifest_stamp','latest_case_result'):
            st.session_state.pop(key,None)
    with tabs[0]:
        if tabs[0].open:
            st.session_state.setdefault('data_root', str(root.parent))
            data_root = st.text_input("实验目录", key="data_root", persist_state="session")
            with st.expander('文件存放结构示例'):
                st.code('实验总目录/\n  experiment.xml           # 可直接放在总目录\n  Li_2015/*.xml             # 子目录可自由命名\n  Shi_2018/set1/*.xml       # 支持多级子目录\n  pw/*.xml\n  .respecth/               # 内部记录和归档，不扫描\n\n项目保存位置/               # 可与实验目录独立\n  inputs/                  # 上传与机理转换\n  .cache/                  # 临时会话\n  results/                 # 分析、另存项目快照和导出', language='text')
            try:
                available = discover_experiments(data_root)
            except OSError as exc:
                st.error(str(exc))
                available = []
            if available:
                st.caption(f'已找到 {len(available)} 份实验 XML')
            else:
                st.warning('未找到可选 XML。请检查路径和文件后缀；归档或隐藏目录中的单份文件可通过下方完整路径手动读取。')
            from pyteck.respecth.ui_data_selection import render_experiment_selection
            state['historical_datasets'] = draft.get('datasets', [])
            render_experiment_selection(available, data_root)
            with st.expander('手动添加 XML 路径'):
                st.text_area("其他 XML 路径（每行一份）", key="input_extra", persist_state="session")
            mechanism_text = _mechanism_picker(root, notice_slot)
            backend_active = bool(state.get('run_controls_active')) or run_owner(state.get('output', session_output))['active']
            try:
                entries = load_yaml(mechanism_text)
                if not isinstance(entries, list) or any(not isinstance(e, dict) or not e.get('id')
                                                        or not e.get('path') for e in entries):
                    raise ValueError('机理列表需要有效的 id 和 path。')
                if entries != state['mechanism_entries']:
                    raise ValueError('请先应用高级机理列表。')
                draft_ids = [m['id'] for m in entries]
                previous = state.get('input_run_options')
                if previous != draft_ids:
                    chosen = state.get('input_run_ids', draft_ids)
                    state['input_run_ids'] = [m for m in draft_ids if m in chosen or
                        (previous is not None and m not in previous and not state.get('selection_unknown'))]
                    state['input_run_options'] = draft_ids
                st.multiselect('本次使用机理', draft_ids, key='input_run_ids', persist_state='session')
                selected = ExperimentSelection.from_sources(state.get('input_datasets', []),
                                                             state.get('input_extra', ''), data_root)
                if not config_error and (entries or selected.paths or draft):
                    paths = list(dict.fromkeys([*draft.get('datasets', []), *selected.paths]))
                    data = ({**draft, 'datasets': paths, 'mechanisms': entries} if draft else
                            merge_inputs({}, paths, entries, session_output))
                    edit_selection(state, data, selected, state.get('input_run_ids', []), root=root)
                    state.pop('data_scope_error', None)
                elif config_error:
                    raise ValueError(config_error)
            except (AttributeError, OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
                state['data_scope_error'] = str(error)
                mark_selection_pending(state, error)
                st.warning(str(error))
            _update_pending(state, draft, root, 'data', error=state.get('data_scope_error'))
            if st.button("应用输入并配置任务", type="primary", disabled=(backend_active or
                    bool(state.get('data_scope_error')) or 'selection_editing' not in state)):
                clear_action_notice(notice_slot)
                try:
                    selected = _apply_inputs(root)
                    action_success(f'输入已应用：{len(selected.paths)} 份 XML、{len(state["run_mechanism_ids"])} 个机理；请在任务配置继续检查。')
                    _go('config')
                    st.rerun()
                except (AttributeError, KeyError, OSError, ValueError, TypeError, yaml.YAMLError) as error:
                    st.error(str(error))
            imported = st.file_uploader("导入运行配置", type=["yaml", "yml", "json"])
            import_base = st.text_input("导入配置的相对路径基准目录", str(root))
            if imported and st.button("使用导入配置"):
                clear_action_notice(notice_slot)
                try:
                    imported_config = RunConfig.from_dict(load_yaml(imported.getvalue().decode("utf-8-sig")), Path(import_base))
                    imported_data = imported_config.to_dict()
                    import_v1_selection(state, imported_data, root=root)
                    state['config_text'] = yaml.safe_dump(imported_data, allow_unicode=True, sort_keys=False)
                    state['selection_ui_config_text'] = state['config_text']
                    state['run_mechanism_ids'] = state['selection_applied']['selector']['mechanism_ids']
                    for key in ('selection_unknown', 'data_scope_error', 'pending_edit_page',
                                'advanced_config_baseline', 'advanced_config_text', 'grid_controls_source',
                                'ignition_policy_source', 'task_pending_solver', 'task_numeric_context',
                                'task_numeric_edit', 'task_advanced_context', 'task_grid_target'):
                        state.pop(key, None)
                    _restore_selection_widgets(state, state['selection_editing'])
                    action_success(f'配置导入成功：{len(imported_config.datasets)} 份 XML、{len(imported_config.mechanisms)} 个机理。')
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))
    configured_data = {**draft, 'output': state.get('output', session_output)}
    if page != 'data':
        _update_pending(state, configured_data, root, page, error=config_error)
    if state.get('reuse_config_text') != config_text:
        state['reuse_config_text'] = config_text
        state['run_reuse_directories'] = '\n'.join(configured_data.get('reuse_results', []))
    def selected_config(*, force_new=False):
        data = runnable_config(state, root=root).to_dict()
        from pyteck.respecth.session_runs import plan_session_run, reuse_directories
        data['reuse_results'] = reuse_directories(
            state.get('run_reuse_directories', data.get('reuse_results', [])), root)
        return RunConfig.from_dict(plan_session_run(data, state, root, force_new=force_new), root)

    def precheck_selected():
        from pyteck.respecth.ui_progress import operation_progress
        with st.status('正在检查任务条件', expanded=True) as check_status:
            st.markdown(
                '- 检查运行环境、求解参数和保存位置\n'
                '- 解析实验 XML 中的工况、组分和单位\n'
                '- 读取或转换机理，校验相、物种和热力学数据\n'
                '- 匹配实验与机理物种，生成加密工况并核对模型条件\n'
                '- 汇总输入问题并保存检查报告')
            with operation_progress('检查任务条件') as progress:
                config = selected_config()
                plan, experiments, cases, notes = precheck_selection(
                    state, root=root, output=config.output, progress=progress)
                state.update(run_config=config.to_dict(), prepared_count=len(cases), prepared_cases=cases,
                             checked_text=config_text, checked_signature=plan.plan_id,
                             checked_mechanisms=state['run_mechanism_ids'].copy())
                st.write('正在汇总输入问题并保存检查报告…')
                preview = [{"实验": Path(e.path).name, "类型": e.kind,
                            "原始点数": sum(len(g.points) for g in e.groups),
                            "观测值数": sum(len(s.y) for s in e.observations),
                            "求解任务数": sum(c.experiment_id==e.id for c in cases),
                            "测量曲线": len(e.observations), "解析问题": "; ".join(e.issues)} for e in experiments]
                invalid = [{"工况": c.id[:12], "机理": c.mechanism.id,
                            "问题": "; ".join(c.issues)} for c in cases if c.issues]
                st.session_state["precheck_report"] = {"preview": preview, "settings": {e.path: dataset_config(e, config) for e in experiments}, "invalid": invalid, "notes": notes}
                (Path(config.output) / "precheck-config.yaml").write_text(yaml.safe_dump(config.to_dict(), allow_unicode=True, sort_keys=False), encoding="utf-8")
            check_status.update(label=f'检查完成 · {len(cases)} 个工况 · {len(invalid)} 个输入问题',
                                state='complete', expanded=False)
    with tabs[1]:
        if tabs[1].open:
            check_actions = st.container(border=True)
            from pyteck.respecth.ui_task_controls import render_task_controls
            render_task_controls(configured_data, root, disabled=bool(st.session_state.get('run_controls_active')))
            from pyteck.respecth.ui_backend import render_backend_controls
            backend_active = bool(st.session_state.get('run_controls_active')) or run_owner(st.session_state.get('output', session_output))['active']
            render_backend_controls(configured_data, prefix='check_backend_', disabled=backend_active)
            from pyteck.respecth.ui_solver_controls import render_solver_advanced_controls
            render_solver_advanced_controls(configured_data, disabled=backend_active, show_numerics=False)
            with st.expander('高级配置（YAML）'):
                reset_defaults = st.checkbox('确认恢复默认配置（保留输入与机理映射，重置模型、网格、评分和绘图设置）', key='reset_defaults_confirm', disabled=backend_active)
                if st.button('恢复默认配置', disabled=backend_active or not reset_defaults):
                    from pyteck.respecth.ui_state import apply_config
                    mechanisms = [{k:v for k,v in m.items() if k!='grid'} for m in configured_data.get('mechanisms',[])]
                    defaults = merge_inputs({}, configured_data.get('datasets',[]), mechanisms, session_output)
                    apply_config(st.session_state, defaults)
                    st.rerun()
                if state.get('advanced_config_baseline') != config_text and not _advanced_pending(state):
                    state['advanced_config_text'] = config_text
                    state['advanced_config_baseline'] = config_text
                advanced = st.text_area('完整配置（可编辑）', key='advanced_config_text', height=300, persist_state='session', disabled=backend_active)
                if advanced != config_text:
                    st.info('有待应用设置；未应用内容会保留在此编辑框。')
                    if state.get('advanced_config_baseline') != config_text:
                        st.warning('任务设置已更新。应用高级 YAML 会以编辑框中的内容覆盖当前设置。')
                if st.button('应用高级配置', disabled=backend_active or advanced == config_text):
                    try:
                        parsed = RunConfig.from_dict(load_yaml(advanced), root).to_dict()
                        from pyteck.respecth.ui_state import apply_config
                        apply_config(state, parsed)
                        state['advanced_config_baseline'] = advanced
                        st.rerun()
                    except Exception as error:
                        st.error(f'未应用配置：{error}')
            _update_pending(state, configured_data, root, 'config', error=config_error)
            checked = selection_precheck_valid(state, root=root)
            report = state.get('precheck_report') if checked else None
            pending_edits = bool(state.get('pending_edit_page'))
            ready_to_check = not pending_edits and selection_is_applied(state, root=root)
            if ready_to_check:
                try:
                    runnable_config(state, root=root)
                except (AttributeError, KeyError, TypeError, OSError, ValueError, yaml.YAMLError) as error:
                    ready_to_check = False
                    st.caption(str(error))
            with check_actions:
                if checked:
                    count = st.session_state.get('prepared_count', 0)
                    blocked = len(report.get('invalid', []))
                    (st.warning if blocked else st.success)(
                        f'当前配置已检查 · {count} 个工况 · {blocked} 个输入受阻；配置未变化时无需重复检查。')
                    signature = st.session_state['checked_signature']
                    if state.get('confirmation_context') != signature or 'confirmed' not in state:
                        state['confirmation_context'] = signature
                        state['confirmed'] = state.get('selection_confirmed') == signature
                    if st.checkbox('确认采用检查报告中的模型条件与加密规则', key='confirmed', persist_state='session'):
                        confirm_selection(state, signature, root=root)
                    else:
                        state.pop('selection_confirmed', None)
                else:
                    st.info('当前配置尚未检查或已发生变化，请先检查任务条件。')
                if pending_edits:
                    st.caption('有尚未应用的编辑，请先应用或放弃修改。')
                elif checked and not st.session_state.get('confirmed'):
                    st.caption('请先勾选上方确认项，再前往运行。')
                elif checked and st.session_state.get('prepared_count', 0) <= len(report.get('invalid', [])):
                    st.caption('没有可运行的工况，请先修正检查报告中的输入问题。')
                with st.container(horizontal=True):
                    check_requested = st.button('检查任务条件', disabled=backend_active or not ready_to_check or checked)
                    can_proceed = (checked and st.session_state.get('confirmed') and not pending_edits
                        and st.session_state.get('prepared_count', 0) > len(report.get('invalid', [])))
                    st.button('前往运行', on_click=_go, args=('run',), type='primary',
                              disabled=not can_proceed)
            if check_requested:
                clear_action_notice(notice_slot)
                try:
                    with check_actions:
                        precheck_selected()
                    report = st.session_state['precheck_report']
                    destination = Path(st.session_state['run_config']['output']) / 'precheck-config.yaml'
                    action_success(f'预检查完成，配置已保存：{destination}。共 {st.session_state["prepared_count"]} 个工况，其中 {len(report["invalid"])} 个有输入问题；详见下方报告。', notice_slot)
                    st.rerun()
                except Exception as exc:
                    st.session_state.pop("checked_text", None)
                    st.error(str(exc))
            if checked:
                with st.expander(f"检查报告与提醒（{len(report.get('notes', []))} 条提醒）", expanded=False):
                    st.dataframe(report['preview'], width='stretch')
                    st.write('实际模型设置')
                    st.json(report['settings'])
                    if report['invalid']:
                        st.dataframe(report['invalid'], width='stretch')
                    for note in dict.fromkeys(report['notes']):
                        st.warning(note)
            downloadable = ''
            if checked:
                try:
                    export_scope = deepcopy(state['selection_applied'])
                    export_scope['config']['output'] = session_output
                    downloadable = export_runnable_yaml(
                        {'selection_editing': state['selection_editing'], 'selection_applied': export_scope},
                        root=root)
                except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as error:
                    st.warning(f'可运行配置无法下载：{error}')
            st.download_button('下载配置', downloadable, file_name='config.yaml',
                               mime='application/yaml', disabled=not downloadable)
    with tabs[2]:
        if tabs[2].open:
            task_output = configured_data.get('output') or st.session_state.get('output')
            active = restore_run_state(st.session_state, task_output)
            st.session_state['run_controls_active']=active
            from pyteck.respecth.ui_backend import backend_caption
            st.caption(backend_caption(configured_data))
            st.write('本次机理：' + '、'.join(st.session_state.get('run_mechanism_ids', [])))
            st.button('修改实验与机理', on_click=_go, args=('data',), disabled=active)
            grid_modes = [f"{m['id']}：{'加密' if m.get('grid', configured_data.get('grid', {})).get('enabled', False) else '无加密（仅实验工况点）'}"
                          for m in configured_data.get('mechanisms', []) if m['id'] in st.session_state.get('run_mechanism_ids', [])]
            if grid_modes:
                st.caption('本次工况模式：' + '；'.join(grid_modes))
            selector = (state.get('selection_applied') or {}).get('selector', {})
            selected_xml = set(selector.get('table', ())) | set(selector.get('manual', ()))
            st.write(f"当前准备运行：{len(selected_xml)} 份 XML；机理：{', '.join(st.session_state.get('run_mechanism_ids', [])) or '尚未选择'}。")
            from pyteck.respecth.ui_solver_controls import render_solver_advanced_controls
            render_solver_advanced_controls(configured_data, disabled=active)
            strategy = st.radio('执行策略', ['继续未完成任务','重试失败工况','全部重算'], horizontal=True, disabled=active, key='run_strategy', persist_state='session')
            force_rerun = strategy == '全部重算'
            st.session_state['force_rerun'] = force_rerun
            reuse_text = st.text_area('复用其他结果目录（可选，每行一个）', disabled=active or force_rerun, key='run_reuse_directories', persist_state="session")
            if force_rerun:
                st.info('本次全部重新求解，不使用缓存。旧结果先备份保留；重算不会默认删除历史成果。')
            else:
                st.info('保留已完成的成功工况。调整求解方式、容差等数值设置后，已有成功结果继续使用原设置，失败和未完成工况采用新设置；机理或物理模型条件改变时重新匹配。需要用新设置重算成功工况时，选择“全部重算”。')
            _update_pending(state, configured_data, root, 'run', error=config_error)
            checked = selection_precheck_valid(state, root=root)
            checked_plan = state['selection_prechecked']['plan'] if checked else None
            confirmed = checked and state.get('selection_confirmed') == checked_plan.plan_id
            if checked:
                state['confirmed'] = confirmed
            if not checked:
                st.info('当前配置或所选机理已变化，请到任务配置页检查。已有结果仍可直接查看、评分和绘图。')
                st.button('前往任务配置', on_click=_go, args=('config',))
            elif not confirmed:
                st.info('请到任务配置页确认检查报告中的模型条件。')
                st.button('前往任务配置', on_click=_go, args=('config',))
            if active:
                st.info("已连接后台运行任务（刷新页面不会停止计算）；结束或取消后可启动下一批次。")
            if checked:
                report = st.session_state.get('precheck_report', {})
                st.write(f"本次预检查：{st.session_state.get('prepared_count', 0)} 个工况；{len(report.get('invalid', []))} 个输入受阻。")
                if report.get('invalid'):
                    st.warning('输入受阻工况会记录为 invalid_input，并不执行求解。请到条件检查页查看完整原因。')
                    with st.expander('受阻原因汇总'):
                        st.dataframe([{'原因': reason, '工况数': count} for reason, count in Counter(r['问题'] for r in report['invalid']).items()], hide_index=True, width='stretch')
            retry_failed = strategy == '重试失败工况'
            st.session_state['retry_failed'] = retry_failed
            plan_ready = False
            if checked:
                st.subheader('本次任务预览（当前选择）')
                refresh_plan = st.button('刷新本次缓存统计', disabled=active)
                progress_path = Path(st.session_state['run_config']['output'])/'progress.json'
                stamp = progress_path.stat().st_mtime_ns if progress_path.exists() else 0
                signature = (checked_plan.plan_id, force_rerun, retry_failed, reuse_text, stamp)
                try:
                    if refresh_plan or state.get('workload_signature') != signature:
                        from pyteck.respecth.workload import preview_workload
                        plan_config = selected_config()
                        from pyteck.respecth.ui_progress import operation_progress
                        plan_config.retry_failed = retry_failed
                        with operation_progress('核对本次工况与已有结果') as progress:
                            st.session_state['workload_preview'] = preview_workload(st.session_state['prepared_cases'], plan_config, force=force_rerun, progress=progress)
                        st.session_state['workload_signature'] = signature
                    plan = st.session_state['workload_preview']
                    plan_ready = any(not c.issues for c in st.session_state.get("prepared_cases", []))
                    totals = plan['totals']
                    columns = st.columns(4)
                    for col, label, field in zip(columns, ['总工况', '已处理 / 可复用', '待处理', '预计新求解（最多）'], ['total','processed','pending','new_solves']):
                        col.metric(label, totals.get(field, 0))
                    labels = {'mechanism':'机理','total':'总工况','processed':'已处理 / 可复用','success':'已有计算成功',
                              'retained_failed':'保留失败记录','pending':'待处理','indeterminate':'待对账确认',
                              'blocked':'待记录输入受阻','new_solves':'预计新求解（最多）',
                              'scoring':'实验评分工况','dense':'绘图加密工况'}
                    st.dataframe([{labels[k]:v for k,v in row.items()} for row in plan['mechanisms']], hide_index=True, width='stretch')
                except Exception as exc:
                    st.error(f'本次任务统计失败：{exc}')
            cpu_count = os.cpu_count() or 1
            try:
                configured_workers = int((load_yaml(config_text) or {}).get("workers", 0))
            except (ValueError, TypeError, AttributeError):
                configured_workers = 0
            workers = st.number_input("并行进程数", min_value=1, max_value=cpu_count,
                                      value=min(cpu_count, configured_workers or min(4, max(1, cpu_count-1))),
                                      disabled=active, help="独立工况在不同进程中同时求解；延续模式按前驱顺序运行。")
            timeout_hours = st.number_input('单个任务最长运行时间（小时）', min_value=0.000001,
                value=float(configured_data.get('task_timeout_seconds', 7200))/3600,
                step=0.25, format='%.2f', key='task_timeout_hours', disabled=active,
                help='包括加载与求解。超时跳过该工况并记录原因，其他工况继续。',
                persist_state='session')
            launch = st.button("全部重算" if force_rerun else "重试失败工况" if retry_failed else "开始 / 继续运行", type="primary", disabled=active or not checked or not plan_ready or not confirmed)
            discard_previous = False
            if not (confirmed and force_rerun and plan_ready):
                state.pop('rerun_confirmation', None)
            if launch and force_rerun:
                state['rerun_confirmation'] = checked_plan.plan_id
                launch = False
            if checked_plan and state.get('rerun_confirmation') == checked_plan.plan_id and not active:
                with st.container(border=True):
                    st.info('重新计算所选工况；已有结果先备份保留。删除成果请使用独立维护入口。')
                    analysis = state.get('analysis_process')
                    busy_analysis = analysis is not None and analysis.poll() is None
                    if busy_analysis:
                        st.info('单工况分析仍在运行，请结束后再确认重算。')
                    confirm, cancel = st.columns(2)
                    if confirm.button('确认并开始全部重算', type='primary', disabled=busy_analysis or not confirmed):
                        launch = True
                        state.pop('rerun_confirmation', None)
                    if cancel.button('取消重算'):
                        state.pop('rerun_confirmation', None)
                        st.rerun()
            if launch:
                try:
                    if not confirmed:
                        raise ValueError('检查或确认已失效，请重新检查。')
                    validate_dispatch_case_ids(state, checked_plan.plan_id,
                                               checked_plan.eligible_case_ids, root=root)
                    config = selected_config(force_new=force_rerun)
                    config.retry_failed = retry_failed
                    config.workers = int(workers)
                    config.task_timeout_seconds = float(timeout_hours)*3600
                    if restore_run_state(st.session_state, config.output):
                        st.warning('该结果目录已有后台任务，已阻止重复启动。请查看当前批次实时状态。')
                        st.rerun()
                    events, cancellation = queue.Queue(), threading.Event()
                    worker = threading.Thread(
                        target=_worker, args=(config, events, cancellation, force_rerun, discard_previous),
                        kwargs={'plan': checked_plan, 'input_signature': precheck_signature(config.to_dict())},
                        daemon=True)
                    st.session_state.update(worker=worker, events=events, cancellation=cancellation,
                                            output=config.output, progress=(0, 1, "开始"), error="", completion="")
                    working = state.setdefault('project_working_set', {})
                    working['run_candidates'] = list(dict.fromkeys(
                        [*working.get('run_candidates', []), config.output]))
                    st.session_state['auto_load_run_output'] = config.output
                    persist_session_from_streamlit(root)
                    st.session_state["launched_selection"] = {"text": config_text, "mechanisms": st.session_state["run_mechanism_ids"].copy()}
                    worker.start()
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))
            if st.button("取消运行", disabled=not active):
                cancellation=st.session_state.get('cancellation')
                if cancellation is not None: cancellation.set()
                if cancel_run(task_output):
                    st.success('已提交取消请求，正在等待当前求解器安全退出；已完成结果保留。')
            snapshot_source = st.session_state.get('output') or configured_data.get('output')
            if st.button('载入 / 刷新计算结果', disabled=not snapshot_source,
                         help='运行中自动载入已完成结果快照；结束后载入完整批次。可用于评分、绘图和工况分析，再次点击刷新新增结果。'):
                try:
                    with st.spinner('正在载入可用的计算结果…'):
                        load_results_into_session(snapshot_source)
                    show_result_load_notice()
                except Exception as exc:
                    st.error(f'载入失败：{exc}')
            _progress_panel()
    with tabs[3]:
        if tabs[3].open:
            loaded = st.session_state.get("loaded_run")
            if loaded:
                manifest, experiments, cases, results = loaded
                _loaded_scope(manifest)
                _result_summary(manifest, "loaded")
                from pyteck.respecth.coverage import dataset_coverage
                with st.expander('XML × 机理覆盖分类（仅原始实验点）', key="score_coverage_panel", on_change="rerun") as details:
                    if details.open:
                        st.dataframe(dataset_coverage(experiments,cases,results),hide_index=True,width='stretch')
                with st.expander('指标说明'):
                    _score_definitions()
                default_score = yaml.safe_dump(manifest["config"].get("scoring", {}), allow_unicode=True)
                st.session_state.setdefault("score_text", default_score)
                with st.expander('评分设置（无需重新模拟）'):
                    score_options = load_yaml(st.session_state['score_text']) or {}
                    weight_rows = [{'类别':category,'对象':name,'权重':float(value)} for category, values in [('实验类型', {k:score_options.get('type_weights',{}).get(k,1) for k in sorted({e.kind for e in experiments})}),('物种', {k:score_options.get('species_weights',{}).get(k,1) for k in sorted({o.species for e in experiments for o in e.observations if o.species})})] for name,value in values.items()]
                    edited_weights = st.data_editor(weight_rows,disabled=['类别','对象'],hide_index=True,key='score_weight_editor')
                    if st.button('应用评分设置'):
                        try:
                            for category, field in [('实验类型','type_weights'),('物种','species_weights')]:
                                values = {r['对象']:float(r['权重']) for r in edited_weights if r['类别']==category}
                                if any(not 0 <= v < float('inf') for v in values.values()):
                                    raise ValueError('权重须为有限非负数。')
                                score_options[field] = {**score_options.get(field,{}),**values}
                            st.session_state['score_text'] = yaml.safe_dump(score_options,allow_unicode=True)
                        except Exception as error:
                            st.error(str(error))
                    score_text = st.text_area("高级评分设置与全零尺度（SI，YAML）", key="score_text", persist_state="session")
                try:
                    evaluation = evaluate_results(experiments, results, load_yaml(score_text) or {}, cases)
                    _score_charts(manifest, evaluation)
                    st.subheader("评分明细与正式总榜")
                    st.dataframe(evaluation["formal"]["mechanisms"], width="stretch")
                    if not evaluation["formal"]["ranking"]:
                        st.warning("本次未满足正式总榜要求。下面的成功部分评分仅用于诊断，不能作为完整机理排名。")
                    st.write("正式总榜", evaluation["formal"]["ranking"])
                    st.write(f"共同成功测量点：{evaluation['common_points']}；排除：{evaluation['excluded_points']}")
                    st.dataframe(evaluation["common_success"]["mechanisms"], width="stretch")
                    with st.expander('评分曲线明细', expanded=view=='details'):
                        st.dataframe(evaluation["formal"]["curves"], width="stretch")
                    from pyteck.respecth.analysis_ui import diagnostic_candidates
                    valid_cases, _, _ = diagnostic_candidates(experiments, cases, results)
                    if valid_cases:
                        by_case = {str(index):c for index,c in enumerate(valid_cases)}
                        selected_cases = st.multiselect('选择待分析工况', list(by_case), format_func=lambda k:f'{by_case[k].mechanism.id} / {by_case[k].experiment_id} / {by_case[k].group_id} / {by_case[k].condition.scan_value:g}',key='detail_analysis_cases')
                        if st.button('分析选中工况', disabled=not selected_cases):
                            picked = [by_case[k] for k in selected_cases]
                            st.session_state['analysis_entry_context']={'source':st.session_state['loaded_output'],'case_ids':list(dict.fromkeys(c.id for c in picked)), 'selections':[{'case_id':c.id,'group_id':c.group_id,'scan_value':c.condition.scan_value} for c in picked]}
                            _go('analysis')
                            st.rerun()
                    if st.button("保存新评分（不重新模拟）"):
                        clear_action_notice(notice_slot)
                        directory = st.session_state.get('loaded_work_output',st.session_state['loaded_output'])
                        atomic_json(Path(directory) / "evaluation.json", evaluation)
                        export_results({"output": directory, "evaluation": evaluation, "cases": cases})
                        (Path(directory)/"scoring.yaml").write_text(score_text, encoding="utf-8")
                        action_success(f'评分及配置已保存至 {directory}（evaluation.json、scoring.yaml 与评分表格）；未重新模拟。', notice_slot)
                except Exception as exc:
                    st.error(str(exc))
    with tabs[4]:
        if tabs[4].open:
            loaded = st.session_state.get("loaded_run")
            if loaded:
                manifest, experiments, cases, results = loaded
                _loaded_scope(manifest)
                from pyteck.respecth.ui_figures import render_saved_figures
                if st.button("选择本批次全部数据集和机理"):
                    st.session_state["figure_datasets"] = [e.id for e in experiments]
                    st.session_state["figure_mechanisms"] = sorted({c.mechanism.id for c in cases})
                    st.session_state["figure_specific"] = False
                    st.session_state["mechanisms_initialized_output"] = st.session_state["loaded_output"]
                    action_success(f'已选择本批次全部 {len(experiments)} 个数据集和 {len(st.session_state["figure_mechanisms"])} 个机理；点击“更新图表”更新图表。', notice_slot)
                available_mechanisms = sorted({c.mechanism.id for c in cases})
                if st.session_state.get("mechanisms_initialized_output") != st.session_state["loaded_output"]:
                    directory = Path(st.session_state.get('loaded_work_output',st.session_state['loaded_output']))
                    saved = load_yaml((directory/"figure.yaml").read_text(encoding="utf-8")) if (directory/"figure.yaml").exists() else {}
                    st.session_state["figure_mechanisms"] = [m for m in saved.get("mechanisms",available_mechanisms) if m in available_mechanisms]
                    st.session_state["mechanisms_initialized_output"] = st.session_state["loaded_output"]
                chosen_mechanisms = st.multiselect("绘图机理（默认全部，可选择一个或多个）", available_mechanisms, key="figure_mechanisms", persist_state="session")
                all_series = {s.id: f"{Path(e.path).stem} / {s.species or s.quantity} / {s.instrument or s.group_id}"
                              for e in experiments for s in e.observations}
                from pyteck.respecth.coverage import dataset_options
                coverage_options,coverage_records=dataset_options(experiments,cases,results,chosen_mechanisms)
                filter_mode=st.selectbox('按 XML 模拟覆盖情况筛选',['全部','有模拟曲线','全部完成','部分完成','未运行','计算失败或不可用'],key='figure_coverage_filter', persist_state="session")
                eligible=[e.id for e in experiments if filter_mode=='全部' or
                    (filter_mode=='有模拟曲线' and coverage_options[e.id]['available']) or coverage_options[e.id]['category']==filter_mode]
                all_dataset_ids = [e.id for e in experiments]
                st.session_state['figure_datasets']=[identity for identity in st.session_state.get('figure_datasets',all_dataset_ids) if identity in all_dataset_ids]
                dataset_names = {identity:coverage_options[identity]['label'] for identity in eligible}
                with st.expander('模拟覆盖明细', key='figure_coverage_details', on_change='rerun') as details:
                    if details.open:
                        st.dataframe(coverage_records,hide_index=True,width='stretch')
                chosen_datasets = st.multiselect("绘图数据集（每个 set 默认全部物种）", all_dataset_ids,
                                                key="figure_datasets", format_func=lambda k: dataset_names.get(k, next((Path(e.path).name for e in experiments if e.id==k), k)+"（不在当前覆盖筛选内）"), persist_state="session")
                eligible_series = [s.id for e in experiments if e.id in chosen_datasets for s in e.observations]
                specific = st.checkbox("只绘制指定物种 / 曲线", key="figure_specific", persist_state="session")
                if specific:
                    st.session_state['figure_series'] = [s for s in st.session_state.get('figure_series', eligible_series) if s in eligible_series]
                    chosen = st.multiselect("绘制曲线", eligible_series, key="figure_series", format_func=all_series.get, persist_state="session")
                else:
                    chosen = eligible_series
                    st.caption(f"已选择 {len(chosen_datasets)} 个数据集、{len(chosen)} 条曲线")
                availability=plot_availability(experiments,cases,results,chosen_datasets,chosen_mechanisms,chosen)
                absent=[r for r in availability if not r['可绘制预测点']]
                if absent:
                    st.warning('所选数据存在没有模拟预测的 XML / 机理组合；对应图片只有实验点，不能作为完整机理对比。')
                if availability:
                    with st.expander('所选数据的缺失原因',key='figure_missing_details',on_change='rerun') as details:
                        if details.open:
                            st.dataframe(availability,hide_index=True,width='stretch')
                    if any('旧版本输入限制' in r['说明'] for r in absent):
                        st.info('旧版本输入限制已移除。此前未计算的工况需要重新运行；重绘不会补算缺失工况。')
                if not chosen or not chosen_mechanisms:
                    st.warning("请选择至少一个数据集 / 曲线和一个机理后再重绘。")
                with st.expander("绘图选项", expanded=True):
                    columns = st.number_input("子图列数", 1, 8, key="figure_columns", persist_state="session")
                    st.caption('宏观量默认每个 set 单独成图；在下方“图表展示方式 → 合成图”中选择需要叠加的 set。')
                    unit = st.selectbox("摩尔组成显示单位", ["ppm", "mole fraction", "percent"], key="figure_unit", persist_state="session")
                    with st.expander("坐标、图例与工况说明设置"):
                        reciprocal = st.checkbox("点火横轴使用 1000/T", key="figure_reciprocal", persist_state="session")
                        legend = st.checkbox("显示图例", key="figure_legend", persist_state="session")
                        linewidth = st.slider("线宽", .5, 4., key="figure_linewidth", persist_state="session")
                        if st.session_state.get('conditions_initialized_output') != st.session_state['loaded_output']:
                            directory = Path(st.session_state.get('loaded_work_output',st.session_state['loaded_output']))
                            saved = load_yaml((directory/'figure.yaml').read_text(encoding='utf-8')) if (directory/'figure.yaml').exists() else {}
                            st.session_state.update(figure_conditions=saved.get('conditions',True),
                                figure_conditions_position=saved.get('conditions_position','bottom'),
                                figure_conditions_fontsize=float(saved.get('conditions_fontsize',8)),
                                conditions_initialized_output=st.session_state['loaded_output'])
                        conditions = st.checkbox("显示实验工况说明（从 XML 与实际运行条件读取）", key='figure_conditions', persist_state="session")
                        conditions_position = st.selectbox("工况说明位置", ['bottom','top','upper right','upper left'],
                            format_func=lambda v: {'bottom':'图底部','top':'图顶部','upper right':'首个子图右上角','upper left':'首个子图左上角'}[v],
                            key='figure_conditions_position', persist_state="session")
                        conditions_fontsize = st.number_input("工况说明字号", 5.,20.,key='figure_conditions_fontsize', persist_state="session")
                        extra_style = st.text_area("其他图表设置（YAML：species_order、xlim、ylim、figsize、colors、markers 等）", key="figure_extra", persist_state="session")
                    pending_plot = {'series':chosen,'mechanisms':chosen_mechanisms,'experiments':chosen_datasets,'columns':columns,'unit':unit,'reciprocal':reciprocal,'legend':legend,'linewidth':linewidth,'conditions':conditions,'position':conditions_position,'fontsize':conditions_fontsize,'extra':extra_style}
                    plot_signature = semantic_signature(pending_plot)
                    if st.session_state.get('generated_plot_signature') != (st.session_state.get('loaded_output'), plot_signature):
                        st.info('设置已修改或尚未生成：预览与下载仍使用已生成版本。')
                directory = Path(st.session_state.get('loaded_work_output',st.session_state['loaded_output']))
                def generate_figures(composites, *, changed=None, removed=None):
                    partial = changed is not None or removed is not None
                    if removed is None and (not chosen or not chosen_mechanisms):
                        st.warning('请选择至少一个数据集 / 曲线和一个机理后再生成图表。')
                        return False
                    clear_action_notice(notice_slot)
                    try:
                        if removed is not None:
                            from pyteck.respecth.reporting import remove_composite_figure
                            remove_composite_figure(directory/'figures', removed)
                            saved_path = directory/'figure.yaml'
                            saved_options = load_yaml(saved_path.read_text(encoding='utf-8')) if saved_path.exists() else {}
                            saved_path.write_text(yaml.safe_dump({**(saved_options or {}), 'macro_composites':composites}, allow_unicode=True), encoding='utf-8')
                            action_success('已删除所选合成图；其他图表未更新。', notice_slot)
                            return True
                        options = {**(load_yaml(extra_style) or {}), "series": chosen, "mechanisms": chosen_mechanisms,
                                   "experiments": chosen_datasets, "specific_series": specific,
                                   "columns": columns, "composition_unit": unit,
                                   "macro_layout":"overlay", "macro_composites":composites, "formats":["png"],
                                   "reciprocal_temperature": reciprocal, "legend": legend, "linewidth": linewidth}
                        options.update(conditions=conditions, conditions_position=conditions_position,
                                       conditions_fontsize=conditions_fontsize)
                        options.pop('max_sets_per_figure', None)
                        options.pop('macro_figure_count', None)
                        drawing_progress=st.progress(0.,text='准备绘制图表…')
                        def update_drawing(done,total,message):
                            drawing_progress.progress(done/max(total,1),text=f'绘图 {done}/{total} 张 · {message}')
                        generated = render_figures(experiments, {"cases": cases, "results": results},
                                       {**options, 'macro_composites':[changed] if partial else composites,
                                        "output": str(directory / "figures")},progress=update_drawing,
                                        scope='composites' if partial else 'all')
                        if changed is not None:
                            from pyteck.respecth.reporting import macro_composite_id, remove_composite_figure
                            for old in st.session_state.get('figure_composites', []):
                                if old['set_ids'] == changed['set_ids'] and macro_composite_id(old) != macro_composite_id(changed):
                                    remove_composite_figure(directory/'figures', old)
                        saved_path = directory/'figure.yaml'
                        if partial and saved_path.exists():
                            options = {**(load_yaml(saved_path.read_text(encoding='utf-8')) or {}), 'macro_composites':composites}
                        saved_path.write_text(yaml.safe_dump(options, allow_unicode=True), encoding="utf-8")
                        if generated:
                            if not partial:
                                st.session_state['generated_plot_signature'] = (st.session_state.get('loaded_output'), plot_signature)
                            message = '合成图已生成；其他图表未更新。' if partial else f'图表已重绘：生成 {len(generated)} 个图表文件，保存于 {directory / "figures"}；设置已保存至 figure.yaml。'
                            action_success(message, notice_slot)
                        else:
                            st.warning('设置已保存至 figure.yaml，但未生成图表；请检查所选数据与曲线。')
                        return True
                    except Exception as exc:
                        if 'drawing_progress' in locals(): drawing_progress.empty()
                        st.error(str(exc))
                        return False
                if st.button("更新图表", type='primary', disabled=not chosen or not chosen_mechanisms,
                             key='refresh_figures'):
                    generate_figures(st.session_state.get('figure_composites', []))
                from pyteck.respecth.ui_composites import render_macro_composer
                def composer():
                    render_macro_composer(experiments, cases,
                        {'series':chosen, 'experiments':chosen_datasets, 'output':str(directory/'figures')},
                        generate_figures)
                render_saved_figures(directory / 'figures', composer=composer)
                figures = sorted((directory/'figures').glob('*.png'))
                plot_data = [p.with_suffix('.csv') for p in figures if p.with_suffix('.csv').is_file()]
                from pyteck.respecth.ui_artifacts import deferred_archive
                st.download_button('下载全部图表 X、Y 数据', deferred_archive(directory, plot_data),
                                   'plot-data.zip', 'application/zip', disabled=not plot_data, on_click='ignore')
                with st.expander('按范围导出'):
                    picked_figures = st.multiselect('选择要打包的图表',figures,format_func=lambda p:p.name,key='export_selected_figures')
                    selected_data = [p.with_suffix('.csv') for p in picked_figures if p.with_suffix('.csv').is_file()]
                    st.download_button('下载所选图表 X、Y 数据', deferred_archive(directory, selected_data),
                                       'selected-plot-data.zip', 'application/zip', disabled=not selected_data, on_click='ignore')
                    figure_files = [p.with_suffix(suffix) for p in picked_figures for suffix in ('.png',) if p.with_suffix(suffix).is_file()]
                    st.download_button('下载所选图表',deferred_archive(directory,figure_files),'selected-figures.zip','application/zip',disabled=not picked_figures,on_click='ignore')
            else:
                from pyteck.respecth.ui_projects import render_project_figures
                if not render_project_figures():
                    st.info("先在“误差与覆盖率”载入结果，或打开已保存的图表项目。")
    with tabs[5]:
        if tabs[5].open:
            from pyteck.respecth.analysis_ui import render_analysis_page
            render_analysis_page()
    persist_session_from_streamlit(root)



@st.fragment(run_every="3s")
def _progress_panel():
    events = st.session_state.get("events")
    if events:
        while True:
            try:
                item = events.get_nowait()
            except queue.Empty:
                break
            if item[0] == "progress":
                st.session_state["progress"] = item[1:4]
            elif item[0] == "done":
                st.session_state["completion"] = item[1]
                st.session_state["pending_result_output"] = st.session_state["output"]
                st.session_state.pop('auto_load_run_output', None)
                st.session_state.pop('new_result_available', None)
                st.rerun()
            else:
                st.session_state["error"] = item[1]
                st.rerun()
    n, total, status = st.session_state.get("progress", (0, 1, "尚未运行"))
    # A terminal event describes one case, not the success of the whole batch.
    output = st.session_state.get("output")
    if st.session_state.get('run_controls_active') and output:
        worker=st.session_state.get('worker')
        if not run_owner(output)['active'] and not (worker and worker.is_alive()):
            st.session_state['run_controls_active']=False
            st.rerun()
    # Live updates read a few KB rather than decoding the entire input library
    # (tens of MB) and rebuilding case dictionaries every second.
    if output and (Path(output)/'progress.json').exists():
        try:
            live = json.loads((Path(output)/'progress.json').read_text(encoding='utf-8'))
            worker = st.session_state.get('worker')
            owned=run_owner(output)['active'] or bool(worker and worker.is_alive())
            if owned:
                st.subheader('当前批次实时状态')
                st.caption(f"{live['xml_count']} 份 XML · {', '.join(live['mechanisms'])}")
                st.progress(live['completed_cases']/max(live['total_cases'],1),
                    text=f"已处理 {live['completed_cases']}/{live['total_cases']} · 计算成功 {live['status_counts'].get('success',0)}")
                columns=st.columns(3)
                columns[0].metric('正在求解 / 并行上限', f"{len(live['active'])} / {live.get('workers', '?')}")
                columns[1].metric('待运行',live['pending_cases'])
                columns[2].metric('系统可用内存',f"{psutil.virtual_memory().available/2**30:.1f} GB")
                if live.get('worker_recycle_pending'):
                    st.info('正在等待当前工况完成并回收计算进程；随后自动继续剩余工况。')
                with st.expander('运行统计与保存位置',key='live_details',on_change='rerun') as details:
                    if details.open:
                        st.write('完成状态',live['status_counts'])
                        st.caption(f"缓存跳过 {live['cache_hits']} · 新提交 {live['submitted_cases']} · {output}")
                        st.caption(f"正常回收计算进程 {live.get('worker_recycle_count', 0)} 轮。")
                if live['active']:
                    st.dataframe([{'XML':Path(c['XML']).name,'机理':c['mechanism'],'dataGroup':c['group_id'],
                        '类型':c['kind'],'温度 (K)':c['condition']['temperature'],
                        '原始点':str(c['point_indices'])} for c in live['active']],hide_index=True,width='stretch')
                if live['active']:
                    supports_skip = bool(live.get('supports_case_skip'))
                    active_cases = {case['id']: case for case in live['active']}
                    def skip_label(identity):
                        case = active_cases[identity]
                        condition = case['condition']
                        return (f"{Path(case['XML']).name} · {case['mechanism']} · {case['group_id']} · "
                                f"T = {condition['temperature']} K · P = {condition.get('pressure')} Pa · "
                                f"原始点 {case['point_indices']}")
                    with st.container(horizontal=True, vertical_alignment='bottom'):
                        selected = st.selectbox('选择要取消的运行中工况', list(active_cases),
                            index=0 if len(active_cases) == 1 else None,
                            format_func=skip_label, key='skip_running_case',
                            placeholder='选择工况', disabled=not supports_skip)
                        if st.button('取消所选工况', key='skip_running_case_submit', disabled=selected is None or not supports_skip):
                            from pyteck.respecth.run_ownership import request_skip_case
                            if request_skip_case(output, selected, run_created_utc=live['created_utc']):
                                st.info('已提交跳过请求，其他工况继续计算。')
                            else:
                                st.info('该工况已结束或批次已变化，请查看最新运行状态。')
                    if not supports_skip:
                        st.info('当前批次使用旧版调度器，单工况取消暂不可用。重启服务并继续批次后可使用。')
                if live['status_counts'].get('skipped'):
                    st.caption(f"已跳过 {live['status_counts']['skipped']} 个工况")
                if st.session_state.get('error'):
                    st.error(st.session_state['error'])
                return
            if live['status']=='running':
                st.warning('后台运行进程已停止；以下是最后保存的进度。可载入已完成结果或恢复待运行工况。')
        except (OSError,ValueError,KeyError):
            pass
    if output:
        try:
            path = Path(output) / "manifest.json"
            stamp = path.stat().st_mtime_ns
            if st.session_state.get("progress_manifest_stamp") != (str(path), stamp):
                snapshot = json.loads(path.read_text(encoding="utf-8"))
                from pyteck.respecth.recovery import completed_result
                snapshot["results"] = [completed_result(value) for value in snapshot.get("results", [])]
                st.session_state["progress_manifest"] = snapshot
                st.session_state["progress_manifest_stamp"] = (str(path), stamp)
                cache_dir = Path(output)/'cache'
                st.session_state["latest_case_result"] = max(snapshot.get('results', []), default=None,
                    key=lambda r: (cache_dir/f"{r['case_id']}.json").stat().st_mtime_ns
                    if (cache_dir/f"{r['case_id']}.json").exists() else 0)
            record = st.session_state["progress_manifest"]
            configured = load_yaml(st.session_state.get('config_text', '')) or {}
            scope = scope_summary(record, configured, st.session_state.get('run_mechanism_ids', []))
            launch = st.session_state.get('launched_selection', {})
            from pyteck.respecth.ui_state import precheck_signature
            selected_ids = st.session_state.get('run_mechanism_ids', [])
            current = (scope['same_scope'] and precheck_signature(
                launch.get('text') or record.get('config', {}), selected_ids,
                st.session_state.get('workspace_root')) == precheck_signature(
                configured, selected_ids, st.session_state.get('workspace_root')))
            st.subheader('本次启动的批次结果' if current else '历史批次结果（独立于当前选择）')
            st.write(f"记录机理：{', '.join(scope['mechanisms'])}；{scope['xml_count']} 份 XML。")
            if record.get('execution', {}).get('memory_stop_reason'):
                st.error('该批次停止原因：' + record['execution']['memory_stop_reason'])
            if not current:
                counts = Counter(r['status'] for r in record.get('results', []))
                st.caption(f"历史记录：{len(record.get('results', []))}/{len(record['cases'])}；计算成功 {counts['success']}，其他状态 {dict((k,v) for k,v in counts.items() if k != 'success')}。这不是本次计划的处理进度；本次数量见上方任务预览。")
                return
            completed = record.get("results", [])
            cancelled_count = sum(r['status']=='cancelled' for r in completed)
            pending_count = max(cancelled_count, len(record['cases'])-len(completed))
            processed_count = len(completed)-cancelled_count
            st.progress(processed_count/max(len(record['cases']), 1), text=f"任务处理进度 {processed_count}/{len(record['cases'])}（包含失败工况）")
            if cancelled_count:
                st.warning(f"批次已取消；{cancelled_count} 个工况尚未完成，可恢复运行。已提交的完整成功结果保留。")
            passed=sum(r['status']=='success' for r in completed)
            skipped=sum(r['status']=='skipped' for r in completed)
            failed=sum(r['status'] not in {'success','cancelled','skipped'} for r in completed)
            if record['status'] != 'running':
                message=f"批次状态 {record['status']}：计算成功 {passed}/{len(record['cases'])} · 未成功 {failed} · 已跳过 {skipped} · 待恢复 {pending_count}。"
                if failed or pending_count or skipped: st.warning(message)
                else: st.success(message)
                if record.get('reason'):
                    st.error(record['reason'])
            active_ids = record.get("active_cases")
            end_time = datetime.fromisoformat(record['finished_utc']) if record.get('finished_utc') else datetime.now(timezone.utc) if record['status']=='running' else None
            elapsed = (end_time-datetime.fromisoformat(record["created_utc"])).total_seconds() if end_time else None
            columns = st.columns(4)
            columns[0].metric("已处理工况（不含取消）", f"{processed_count}/{len(record['cases'])}")
            columns[1].metric("正在求解", len(active_ids) if active_ids is not None else "旧批次未记录")
            columns[2].metric("待运行 / 恢复工况", pending_count if record['status'] != 'running' else record.get("pending_cases", "旧批次未记录"))
            columns[3].metric("运行耗时", f"{elapsed/60:.1f} 分钟" if elapsed is not None else "旧记录无结束时间")
            st.caption(f"本批次并行进程：{record.get('workers', record['config'].get('workers', 0))}；结果目录：{output}")
            if record.get('execution', {}).get('worker_recycles'):
                st.caption(f"已正常回收 {len(record['execution']['worker_recycles'])} 轮计算进程；已完成结果保留，后续工况继续运行。")
            if 'cache_hits' in record and 'submitted_cases' in record:
                success_hits = sum(item.get('status')=='success' for item in record['cache_hits'])
                st.write(f"启动时复用记录：{len(record['cache_hits'])}（成功 {success_hits}，其他状态 {len(record['cache_hits'])-success_hits}）；新提交求解：{len(record['submitted_cases'])}。")
            else:
                pass
            experiments = {e['id']: e['path'] for e in record['experiments']}
            by_id = {c['id']: c for c in record['cases']}
            def describe(identity):
                case = by_id[identity]
                condition = case['condition']
                return {"XML": Path(experiments[case['experiment_id']]).name,
                        "dataGroup": case['group_id'], "原始点": str(case['point_indices']),
                        "机理": case['mechanism']['id'], "类型": case['kind'],
                        "温度 (K)": condition['temperature'], "压力 (Pa)": condition['pressure'],
                        "停留时间 (s)": condition.get('residence_time'),
                        "扫描变量": condition['scan_name'], "扫描值 (SI)": condition['scan_value'],
                        "工况 ID": identity[:12]}
            if active_ids:
                st.write("正在求解的 XML 工况")
                st.dataframe([describe(identity) for identity in active_ids], width="stretch", hide_index=True)
                with st.expander("运行中工况的完整入口组成与模型配置"):
                    st.json([{ "XML": experiments[by_id[i]['experiment_id']],
                              "condition": by_id[i]['condition'], "model": by_id[i]['config']}
                             for i in active_ids])
            elif active_ids is None:
                st.info("当前批次在进度功能更新前启动，未记录运行中工况；下面显示最近完成工况。新启动批次将显示实时运行列表。")
            if completed:
                st.write("完成状态", dict(Counter(r['status'] for r in completed)))
                # Manifest result order follows input order, not completion time.
                latest = st.session_state["latest_case_result"]
                st.write("最近完成工况")
                st.dataframe([{**describe(latest['case_id']), "状态": latest['status'], "原因": latest.get('reason', '')}], width="stretch", hide_index=True)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if st.session_state.get("error"):
        st.error(st.session_state["error"])
    if st.session_state.get("completion"):
        st.info('最近启动的任务已结束；处理完成不等于全部成功，请以批次汇总为准。')
    record = st.session_state.get("progress_manifest")
    if record and record['status'] != 'running':
        _result_summary(record, "finished")


def _result_summary(manifest, key):
    summary = summarize_run(manifest)
    st.button('前往结果页面', key=f'go_results_{key}', on_click=_go, args=('results',),
              help='打开结果与图表页面查看本批次结果。')
    st.subheader("运行成果与失败汇总")
    from pyteck.respecth.ui_backend import backend_caption
    st.caption(backend_caption(manifest.get('config', {})))
    backend_versions = manifest.get('backend_runtime') or manifest.get('config', {}).get('solver', {}).get('_backend_runtime') or manifest.get('software', {}).get('chemkin')
    if backend_versions:
        st.write(backend_versions)
    cancelled_count = sum(r['status']=='cancelled' for r in manifest.get('results', []))
    st.write(f"已处理 {summary['completed_cases']-cancelled_count}/{summary['total_cases']} 个工况；"
             f"计算成功 {summary['successful_cases']} 个；未成功 {len(summary['failures'])} 个。")
    if cancelled_count:
        st.caption(f"未成功中包含 {cancelled_count} 个取消待恢复工况；取消状态不代表求解器失败。")
    kinds = {'pfr': '管式反应器', 'jsr': 'JSR', 'ignition': '点火延迟', 'flame': '火焰速度',
             'profile': '激波管组分时间历程', 'burner_profile': '平焰物种轴向剖面'}
    st.dataframe([{'实验类型': kinds.get(r['kind'], r['kind']), '工况数': r['total'],
                   '计算成功': r.get('success', 0), '求解失败': r.get('solver_failed', 0),
                   '输入不完整': r.get('invalid_input', 0),
                   '其他未成功': r['total']-r.get('success', 0)-r.get('solver_failed', 0)-r.get('invalid_input', 0)}
                  for r in summary['by_type']], width="stretch", hide_index=True)
    if summary['failures']:
        st.warning("本次存在未成功工况，可展开查看原因。")
        with st.expander("失败工况明细", key="failure_details_"+key, on_change="rerun") as details:
            if details.open:
                st.dataframe([{'XML': Path(r['XML']).name, '类型': kinds.get(r['kind'], r['kind']),
                               '温度 (K)': r['temperature'], '压力 (Pa)': r['pressure'],
                               '停留时间 (s)': r['residence_time'], '状态': r['status'], '原因': r['reason'],
                               'dataGroup': r['dataGroup'], '原始点': str(r['point_indices']),
                               '机理': r['mechanism'], '工况 ID': r['case_id']}
                              for r in summary['failures']], width="stretch", hide_index=True)
        failure_file = Path(summary['output'])/'failed_cases.csv'
        if failure_file.exists():
            st.download_button("下载失败明细 CSV", failure_file.read_bytes(), 'failed_cases.csv',
                               key=f"failure_download_{key}")
    with st.expander("各 XML 完成情况及结果位置"):
        st.dataframe(summary['by_dataset'], width="stretch", hide_index=True)
        st.write(summary['output'])
    st.download_button("下载运行汇总 JSON", json.dumps(summary, ensure_ascii=False, indent=2),
                       "run_summary.json", key=f"summary_download_{key}")


if __name__ == "__main__":
    main()
