"""Shared immediate loading and visible confirmation for every result entry point."""
from pathlib import Path
import streamlit as st
import yaml
from .result_access import load_result_view
from .yaml_io import load_yaml
from .reporting import export_run_summary


def load_results_into_session(output, *, completed_snapshot=False):
    original = dict(st.session_state)
    state = dict(original)
    previous_source = state.get("loaded_output")
    source = str(Path(output).resolve())
    output, loaded = load_result_view(output, completed_snapshot=completed_snapshot)
    work=Path(output)
    head = loaded[0].get("result_head")
    if head:
        state["result_head"] = head
    else:
        state.pop("result_head", None)
        st.session_state.pop("result_head", None)
    if head or state.get('session_workspace'):
        import hashlib
        import shutil
        session_workspace = state.get("session_workspace")
        if session_workspace:
            work = Path(session_workspace) / "views" / hashlib.sha256(str(output).encode()).hexdigest()[:12]
            work.mkdir(parents=True, exist_ok=True)
        else:
            import tempfile
            from .runner import project_root
            parent = project_root() / ".pyteck/tmp/result-views"
            parent.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix="view-", dir=parent))
        for name in ('figure.yaml','scoring.yaml'):
            if (Path(output)/name).is_file() and not (work/name).exists(): shutil.copy2(Path(output)/name,work/name)
        # Saved project media remains read-only; seed the temporary view once.
        published_figures = Path(output) / ("derived/figures" if head else "figures")
        if published_figures.is_dir() and not (work / "figures").exists():
            shutil.copytree(published_figures, work / "figures", ignore=shutil.ignore_patterns(".previews"))
        manifest=dict(loaded[0]);manifest['config']={**manifest['config'],'output':str(work)}
        loaded=(manifest,*loaded[1:])
    state['loaded_work_output']=str(work)
    state["loaded_run"] = loaded
    state["loaded_output"] = str(output)
    state["loaded_source_output"] = source
    # Apply this widget value before it is rendered on the next rerun, not
    # after the result-directory textbox has already been instantiated.
    state["pending_saved_result_output"] = source
    state.pop("mechanisms_initialized_output",None)
    directory = work
    manifest = state["loaded_run"][0]
    if head is None:
        export_run_summary(manifest)
    scoring = load_yaml((directory / "scoring.yaml").read_text(encoding="utf-8")) if (directory / "scoring.yaml").exists() else manifest["config"].get("scoring", {})
    state["score_text"] = yaml.safe_dump(scoring, allow_unicode=True)
    figure = load_yaml((directory / "figure.yaml").read_text(encoding="utf-8")) if (directory / "figure.yaml").exists() else manifest["config"].get("figure", {})
    series = [s.id for e in state["loaded_run"][1] for s in e.observations]
    state.update(figure_series=[s for s in figure.get("series", series) if s in series],
        figure_composites=figure.get('macro_composites', []),
        figure_composite_picks=[],
        figure_columns=figure.get("columns", 3), figure_unit=figure.get("composition_unit", "ppm"),
        figure_reciprocal=figure.get("reciprocal_temperature", True), figure_legend=figure.get("legend", True),
        figure_conditions=figure.get('conditions', True), figure_conditions_position=figure.get('conditions_position','bottom'),
        figure_conditions_fontsize=float(figure.get('conditions_fontsize',8)),
        figure_linewidth=float(figure.get("linewidth", 1.5)), figure_extra=yaml.safe_dump({k:v for k,v in figure.items() if k not in {"series", "columns", "composition_unit", "reciprocal_temperature", "legend", "linewidth", "conditions", "conditions_position", "conditions_fontsize", "mechanisms", "max_sets_per_figure", "macro_figure_count", "macro_layout", "macro_composites", "experiments", "specific_series"}}, allow_unicode=True))
    selected_series = set(figure.get('series', series))
    state['figure_datasets'] = figure.get('experiments', [e.id for e in state['loaded_run'][1]
        if any(s.id in selected_series for s in e.observations)])
    state['figure_specific'] = figure.get('specific_series', False)
    state['conditions_initialized_output'] = output

    manifest, experiments, cases, results = state['loaded_run']
    verified=sum(r.status=='success' and r.validation.get('passed') is True for r in results)
    message=(f"载入成功：{len(experiments)} 份 XML · {len(cases)} 个工况 · "
             f"计算成功 {verified}，其他或待完成 {len(cases)-verified}；"
             f"机理：{', '.join(sorted({c.mechanism.id for c in cases}))}。")
    if head:
        message = f"载入独立结果（{head['completeness']}）：{head['status']} · 待提交 {head['pending_cases']}。"
    elif manifest.get('snapshot'):
        info = manifest['snapshot']
        activity = '原任务继续运行；' if info.get('source_status') == 'running' else f"来源任务状态：{info.get('source_status', '未知')}；"
        message = (f"载入成功（已完成结果快照）：已提交 {info['committed_cases']}/{len(cases)} · "
                   f"计算成功 {verified} · 待完成 {info['pending_cases']}。"
                   f"{activity}可用于部分结果评分、绘图和单工况分析。正式总榜需完整结果；点击“载入 / 刷新计算结果”刷新新增结果。")
    state['result_load_notice']=message
    state['result_load_directory']=str(Path(output).resolve())
    # Durable state is published once per session by the application action
    # boundary. A workspace-wide last-view file would let tabs overwrite each
    # other's recovery source.
    if previous_source != str(output):
        for key in ("analysis_directories", "analysis_directory", "analysis_comparison_view",
                    "analysis_auto_selection", "analysis_cache_plan_signature"):
            state.pop(key, None)
            st.session_state.pop(key, None)
    st.session_state.update({key: value for key, value in state.items()
                             if key not in original or value is not original[key]})
    st.toast(message,icon='✅')
    return state['loaded_run']


def load_restored_results_into_session(output, *, completed_snapshot=False):
    """Load a persisted result while retaining the user's pending view state.

    Loading a run normally derives score/figure controls from the source and
    clears analysis selections when the source changes. During startup this is
    surprising: the durable state already represents the user's intended view.
    This wrapper snapshots only serializable view controls, delegates the
    normal atomic loader, then restores them after source loading. Runtime
    workers and stale analysis directories are never resurrected.
    """
    from copy import deepcopy
    from .ui_state import persistent_control
    state = st.session_state
    preserve = {}
    for key, value in list(state.items()):
        if key in {'score_text', 'analysis_directories', 'analysis_directory',
                   'analysis_comparison_view', 'analysis_compare_mode',
                   'analysis_compare_quantity', 'analysis_compare_metric'} or \
                persistent_control(key):
            try:
                preserve[key] = deepcopy(value)
            except (TypeError, ValueError):
                continue
    previous_source = state.get('loaded_output')
    loaded = load_results_into_session(output, completed_snapshot=completed_snapshot)
    # Keep analysis selections only when their files still exist. A source
    # change must not make a broken historical path appear to be loaded.
    for key, value in preserve.items():
        if key in {'analysis_directories', 'analysis_directory'}:
            values = value if key == 'analysis_directories' else [value]
            valid = [str(Path(p)) for p in values if p and Path(p).is_dir()]
            if not valid:
                continue
            if key == 'analysis_directories':
                state[key] = valid
            elif valid:
                state[key] = valid[0]
        elif key == 'analysis_comparison_view' and isinstance(value, (tuple, list)):
            path = value[0] if value else None
            if path and Path(path).is_dir():
                state[key] = value
        elif key.startswith('analysis_') and key not in {'analysis_process'}:
            state[key] = value
        elif key.startswith('figure_') or key.startswith('task_') or key.startswith('grid_'):
            state[key] = value
        elif key == 'score_text' and isinstance(value, str):
            state[key] = value
    if previous_source != state.get('loaded_output'):
        state['restored_view_source'] = str(Path(output).resolve())
    return loaded


def show_result_load_notice():
    if st.session_state.get('result_load_notice'):
        st.caption(st.session_state['result_load_notice'])
