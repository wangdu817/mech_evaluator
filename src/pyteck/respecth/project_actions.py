"""One action boundary for project saving, browsing and continuing work.

The draft, frozen runs and the currently displayed result are deliberately
separate. Storage transactions publish first; UI baselines follow publication.
"""
from copy import deepcopy
import json
from pathlib import Path
import logging

import yaml

from .ui_state import mark_saved, reset_draft

_LOG = logging.getLogger(__name__)


def invalidate_catalog(root=None):
    from .ui_result_library import invalidate_catalog as invalidate
    invalidate(root)


def _inside(path, directory):
    return bool(path and directory and Path(path).resolve().is_relative_to(Path(directory).resolve()))


def working_components(state):
    """Return the registered working set without scanning run directories."""
    working = deepcopy(state.get('project_working_set') or {})
    working.setdefault('runs', [])
    working.setdefault('analyses', [])
    working.setdefault('comparisons', [])
    working.setdefault('run_ids', {})
    working.pop('excluded_components', None)
    working['analyses'] = _analysis_candidates(state, working, working.get('pending_run') or state.get('output'))
    return working


def prepare_latest_result_save(state):
    """Register the legacy run control's owned output as an attachment candidate."""
    output = state.get('output')
    if not _inside(output, state.get('session_workspace')):
        return
    output = Path(output).resolve()
    marker = output / 'manifest.json'
    if not marker.is_file():
        return
    manifest = json.loads(marker.read_text(encoding='utf-8'))
    # Include the batch identity when the runner reuses a directory.
    signature = json.dumps([str(output), manifest.get('created_utc'), manifest.get('status')])
    if signature == state.get('latest_project_run') and not state.get('reset_run_save_scope'):
        return
    state['latest_project_run'] = signature
    state.pop('reset_run_save_scope', None)
    working = working_components(state)
    if working.get('primary_run') and working['primary_run'] != str(output):
        working['analyses'] = []
        working['comparisons'] = []
    working.update(pending_run=str(output), primary_run=str(output))
    if str(output) not in working['runs']:
        working['runs'].append(str(output))
    state['project_working_set'] = working


def _has_saveable_results(output):
    from .live_snapshot import _records

    path = Path(output)
    manifest = json.loads((path / 'manifest.json').read_text(encoding='utf-8'))
    return manifest.get('status') != 'running' or bool(_records(path, manifest))


def _analysis_candidates(state, working, run):
    reports = working['analyses']
    if not run or str(run) == str(state.get('loaded_output')):
        if 'analysis_directories' in state:
            reports = state['analysis_directories'] or []
        elif state.get('analysis_directory'):
            reports = [state['analysis_directory']]
    candidates = []
    for value in reports:
        try:
            report = json.loads((Path(value) / 'report.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        children = report.get('analysis_directories')
        if isinstance(children, list):
            candidates.extend(str(Path(child).resolve()) for child in children
                              if (Path(child) / 'report.json').is_file())
        elif isinstance(report.get('case'), dict):
            candidates.append(str(Path(value).resolve()))
    return list(dict.fromkeys(candidates))


def save_current_project(root, state, *, name='', progress=None, attachment_additions=None,
                         confirmed_removed=(), portable=False):
    from .project_repository import save_revision, project_for_revision, revision_info, _source_id
    from .yaml_io import load_yaml
    confirmed_removed = tuple(confirmed_removed)
    if attachment_additions is None and state.get('project_explicit_attachments'):
        attachment_additions = {}
    from .ui_state import read_only_guard
    if reason := read_only_guard(root, state):
        raise ValueError(reason)
    config = load_yaml(state.get('config_text', '')) or {}
    if not isinstance(config, dict):
        raise ValueError('任务草稿必须是配置对象；请先修正或应用有效配置。')
    if 'selection_editing' in state:
        from .selection_service import project_selection_state
        payload = project_selection_state(state)
        if state.get('selection_unknown'):
            payload['unknown'] = True
        config = {**payload['editing']['config'], 'project_selection': payload}
        from .ui_task_controls import pending_task_settings
        from .ui_state import persistent_control
        edits = pending_task_settings(state, payload['editing']['config'])
        controls = {key: state[key] for key in state
                    if (persistent_control(key) and key.startswith(('grid_', 'task_')))
                    or key in ('ignition_policy_source', 'ignition_fallback_enabled',
                               'advanced_config_text', 'advanced_config_baseline')}
        if state.get('data_scope_error'):
            controls.update(data_scope_error=state['data_scope_error'],
                            mechanism_list_yaml=state.get('mechanism_list_yaml', ''))
        if edits or state.get('data_scope_error') or controls.get('advanced_config_text') != controls.get('advanced_config_baseline'):
            config['project_edit_controls'] = controls
    project = state.get('active_project_directory')
    expected = state.get('active_project_revision_id')
    # New legacy callers can save their own run without opening a result first.
    # Existing projects consume only registered candidates or explicit deltas.
    working_state = state
    if not project and not (state.get('project_working_set') or {}).get('pending_run'):
        working_state = dict(state)
        prepare_latest_result_save(working_state)
    working = working_components(working_state)
    run = working.get('pending_run') if attachment_additions is None else None
    no_commits = bool(run and (Path(run) / 'manifest.json').is_file() and not _has_saveable_results(run))
    if run and (no_commits or not (Path(run) / 'manifest.json').is_file()):
        run = None
    from .project_storage import session_project_id
    workspace = state.get('session_workspace')
    identity = session_project_id(workspace) if not project and workspace and (Path(workspace) / 'session.json').is_file() else None
    source = state.get('loaded_output')
    source = str(Path(source).resolve()) if source else None
    view = state.get('loaded_work_output')
    selected_id = working['run_ids'].get(source)
    selected_id = next((key for key, value in (attachment_additions or {}).items()
                        if key.startswith('runs/') and str(Path(value).resolve()) == source), selected_id)
    materialized = source and _inside(source, Path(workspace) / 'views') if workspace else False
    if materialized and source in working['runs'] and Path(source).parent.name == 'runs':
        selected_id = 'runs/' + Path(source).name
    current_included = bool(source and (selected_id or source == run))
    if no_commits and source == working.get('pending_run'):
        current_included = False
    overlays = {selected_id: view} if view and selected_id and selected_id not in confirmed_removed else {}
    analyses = working['analyses'] if attachment_additions is None else []
    comparison = state.get('analysis_comparison_view')
    comparison_owned = comparison and (str(Path(comparison[0]).resolve()) in working['comparisons']
                                      or _inside(comparison[0], workspace))
    path = save_revision(root, name, project=project, expected_revision=expected,
                         project_id=identity, run_output=run, analyses=analyses,
                         comparison=comparison[0] if (attachment_additions is None and comparison_owned
                                                      and (not run or current_included)) else None,
                         postprocessing=view if view and source == run and not selected_id else None,
                         run_overlays=overlays, config=config, progress=progress, replace_snapshot=True,
                         attachment_additions=attachment_additions, confirmed_removed=confirmed_removed,
                         portable=portable)
    # The pointer is already committed. Publish UI baselines after it.
    parent = project_for_revision(path)
    info = revision_info(path)
    project_info = json.loads((parent / 'project.json').read_text(encoding='utf-8'))
    if working_state is not state and 'latest_project_run' in working_state:
        state['latest_project_run'] = working_state['latest_project_run']
        state.pop('reset_run_save_scope', None)
    if run and (Path(run) / 'manifest.json').is_file():
        record = json.loads((Path(run) / 'manifest.json').read_text(encoding='utf-8'))
        if record.get('status') != 'running':
            run_id = _source_id(Path(run), record)
            for key, value in info.get('attachment_sources', {}).items():
                if value == run_id:
                    working['run_ids'][run] = key
                    break
            working.pop('pending_run', None)
        elif confirmed_removed:
            # A removal submitted from the current view must not be reversed
            # by another save of that same running candidate.
            working.pop('pending_run', None)
    for key, value in (attachment_additions or {}).items():
        if key.startswith('runs/') and key in info.get('attachments', ()):
            working['run_ids'][str(Path(value).resolve())] = key
    working['run_ids'] = {key: value for key, value in working['run_ids'].items()
                          if value in info.get('attachments', ())}
    if workspace and project and (Path(workspace) / 'session.json').is_file():
        try:
            session_project_id(workspace, project_info['project_id'])
        except (OSError, ValueError) as error:
            _LOG.warning('项目已保存，会话归属更新失败：%s', error)
    logical = expected if expected and path.name < expected else path.name
    state.update(active_project_directory=str(parent), active_project_id=project_info['project_id'],
                 active_project_name=project_info['name'], active_project_revision_id=logical,
                 project_working_set=working, project_save_ready=info.get('ready', False),
                 project_save_portable=info.get('portable', False),
                 project_missing_inputs=info.get('missing_inputs', []))
    saved = ['config']
    if current_included and selected_id not in confirmed_removed:
        saved.extend(['simulation', 'scoring', 'figures'])
    current_reports = state.get('analysis_directories') or ([state['analysis_directory']]
                       if state.get('analysis_directory') else [])
    if current_reports and all(p in analyses for p in current_reports):
        saved.append('analysis')
    mark_saved(state, saved)
    state['project_notice'] = f"已保存至 {state['active_project_name']}。"
    if no_commits:
        state['project_notice'] += '暂无新增已提交结果。'
    if not info.get('ready', False):
        state['project_notice'] += '草稿缺少必需输入，尚未就绪。'
    state['project_cleanup_pending'] = project_info.get('cleanup_pending', [])
    invalidate_catalog(root)
    return path


def _restore_mapping(state, previous):
    for key in list(state):
        if key not in previous:
            state.pop(key, None)
    for key, value in previous.items():
        if key not in state or state[key] is not value:
            state[key] = value


def open_project(root, state, directory, *, revision=None, continue_project=False, progress=None):
    """Open a project under a rollbackable context-switch transaction."""
    if progress:
        progress(0, 100, '正在准备加载项目，请稍候…')
    if '_switch_previous_state' not in state:
        switch_permission(state, '保留为未保存会话后切换', root)
    try:
        selected = _open_project(root, state, directory, revision=revision,
                                 continue_project=continue_project, progress=progress)
        commit_switch(state, root=root)
        if progress:
            progress(100, 100, '项目加载完成')
        return selected
    except Exception:
        rollback_switch(state)
        raise


def _open_project(root, state, directory, *, revision=None, continue_project=False, progress=None):
    """Validate and stage before replacing anything in the displayed context."""
    from .project_repository import pin_revision, materialize_revision, revision_info
    from .result_access import load_result_view
    from .ui_loading import load_results_into_session
    from .cache_maintenance import release_views
    directory = Path(directory).resolve()
    def report(done, message):
        if progress:
            progress(int(done), 100, message)
    root = Path(root).resolve()
    if not directory.is_relative_to(root):
        raise ValueError('请选择当前工作区内的项目。')
    report(3, '正在检查已保存项目…')
    with pin_revision(directory, revision, with_metadata=True) as (selected, info):
        saved_info = revision_info(selected)
        options = {}
        if progress:
            options['progress'] = lambda done, total, message: report(5 + 60 * done / max(total, 1), message)
        view = materialize_revision(selected, Path(state['session_workspace']), **options)
    project = directory
    draft_file = view / 'draft.yaml'
    if not draft_file.is_file():
        draft_file = view / 'config.yaml'
    draft = yaml.safe_load(draft_file.read_text(encoding='utf-8')) if draft_file.is_file() else {}
    if not isinstance(draft or {}, dict):
        raise ValueError('项目草稿格式错误。')
    runs = sorted(p.parent for p in (view / 'runs').glob('*/manifest.json'))
    if (view / 'simulation/manifest.json').is_file():
        runs.insert(0, view / 'simulation')
    reports = sorted((view / 'analysis').glob('*/report.json'))
    for index, run in enumerate(runs):
        report(65 + 15*index/max(len(runs),1), f'正在检查计算结果 {index+1}/{len(runs)}…')
        load_result_view(run)
    for report_path in reports:
        data = json.loads(report_path.read_text(encoding='utf-8'))
        if not isinstance(data.get('case'), dict):
            raise ValueError(f'分析报告缺少工况身份：{report_path}')
    before = dict(state)
    try:
        release_views(state)
        if continue_project:
            # Target draft/settings must not inherit the outgoing session's
            # invalid YAML or pending solver/figure controls.
            reset_draft(state)
        if runs:
            report(82, '正在载入评分、图表与已保存设置…')
            load_results_into_session(runs[0])
        state['opened_project_directory'] = str(view)
        state['viewed_project_directory'] = str(directory)
        state['viewed_revision_id'] = selected.name if project else '旧格式'
        if reports:
            directories = [str(p.parent) for p in reports]
            state.update(analysis_directories=directories, analysis_directory=directories[0],
                         analysis_process=None, analysis_library_open=True)
        state['pending_main_page'] = 'results' if runs else 'analysis' if reports else 'data'
        state.update(project_save_ready=saved_info.get('ready'), project_save_portable=saved_info.get('portable'),
                     project_missing_inputs=saved_info.get('missing_inputs', []))
        if continue_project:
            report(92, '正在恢复项目配置…')
            from .ui_state import apply_config
            draft = dict(draft or {})
            payload = draft.pop('project_selection', None)
            controls = draft.pop('project_edit_controls', {})
            apply_config(state, draft)
            state.pop('pending_input_datasets', None)
            if payload is None:
                state.update(selection_unknown=True, input_datasets=[], input_extra='',
                             input_run_ids=[], run_mechanism_ids=[])
            else:
                from .selection_service import restore_project_selection
                restore_project_selection(state, payload, root=root)
                if payload.get('unknown') is True:
                    state['selection_unknown'] = True
                editing = state['selection_editing']['selector']
                applied = (state.get('selection_applied') or {}).get('selector', {})
                state.update(input_datasets=editing['table'], input_extra='\n'.join(editing['manual']),
                             input_run_ids=editing['mechanism_ids'],
                             run_mechanism_ids=applied.get('mechanism_ids', []),
                             input_run_options=[m['id'] for m in draft.get('mechanisms', [])])
                if isinstance(controls, dict):
                    from .ui_state import persistent_control
                    state.update({key: value for key, value in controls.items()
                        if (persistent_control(key) and key.startswith(('grid_', 'task_')))
                        or key in ('ignition_policy_source', 'ignition_fallback_enabled',
                                   'advanced_config_text', 'advanced_config_baseline',
                                   'mechanism_list_yaml', 'data_scope_error')})
            state['selection_ui_config_text'] = state['config_text']
            state['project_working_set'] = {'runs': list(map(str, runs)),
                'run_ids': {str(p): f'runs/{p.name}' for p in runs if p.parent.name == 'runs'},
                'primary_run': next((str(p) for p in runs if p.name == 'main'), str(runs[0]) if runs else None),
                'analyses': [str(p.parent) for p in reports]}
            state['saved_component_signatures'] = {}
            mark_saved(state, ['config', 'simulation', 'scoring', 'analysis', 'figures'])
            if project:
                from .project_storage import session_project_id
                session_project_id(state['session_workspace'], info['project_id'])
                state.update(active_project_directory=str(project), active_project_id=info['project_id'],
                             active_project_name=info['name'], active_project_revision_id=(
                                 info.get('logical_revision', selected.name)
                                 if selected.name == info.get('latest_revision') else selected.name))
            else:
                for key in ('active_project_directory', 'active_project_id', 'active_project_name',
                            'active_project_revision_id'):
                    state.pop(key, None)
        state['project_notice'] = f"已{'继续' if continue_project else '打开'}项目：{info.get('name', directory.name)}；未重新计算。"
        if saved_info.get('ready') is False:
            state['project_notice'] += '草稿缺少必需输入，尚未就绪。'
        return selected
    except Exception:
        _restore_mapping(state, before)
        raise


def new_work_session(root, state):
    from .cache_maintenance import release_views
    from .project_storage import new_session
    from .run_ownership import run_owner
    if state.get('output') and run_owner(state['output'])['active']:
        raise ValueError('当前会话正在计算；请结束任务后新建会话。')
    release_views(state)
    reset_draft(state)
    workspace = new_session(root)
    for key in ('active_project_directory', 'active_project_id', 'active_project_name',
                'active_project_revision_id', 'project_working_set', 'viewed_project_directory',
                'viewed_revision_id', 'state_revision', 'state_persistence_session',
                'ui_persistence_signature', 'session_writer_conflict',
                'state_persistence_error', 'project_save_ready', 'project_save_portable',
                'project_missing_inputs', 'project_cleanup_pending'):
        state.pop(key, None)
    state.update(session_workspace=str(workspace), output=str(workspace / 'runs' / 'main'),
                 project_notice='已新建会话。旧会话保留，可从恢复列表返回。')
    return workspace


def commit_switch(state, *, root=None):
    """Dispose outgoing temporary work only after the new project is valid."""
    previous = state.pop('_switch_previous_state', None)
    state.pop('_switch_new_session', None)
    if root is not None and previous and previous.get('session_workspace'):
        from .project_lifecycle import cleanup_idle_sessions
        try:
            # Publish the new context first: the old durable selection can
            # otherwise keep obsolete frozen inputs alive through references.
            from .ui_state import persist_session_state
            persist_session_state(root, state, expected_revision=state.get('state_revision', 0))
            report = cleanup_idle_sessions(root, current_session=state.get('session_workspace'),
                viewer_id=state.get('viewer_id'), selected=[previous['session_workspace']])
            state['project_cleanup_report'] = report
        except (OSError, ValueError) as error:
            state['project_cleanup_report'] = {'errors': [{'reason': str(error)}]}


def rollback_switch(state):
    """Restore the outgoing context and remove only this switch's new session."""
    previous = state.get('_switch_previous_state')
    generated = state.get('_switch_new_session')
    if previous is None:
        return
    _restore_mapping(state, previous)
    if generated:
        import shutil
        directory = Path(generated)
        if directory.is_dir() and (directory / 'session.json').is_file():
            shutil.rmtree(directory)


def switch_permission(state, choice, root, *, create_session=True, attachment_additions=None,
                      confirmed_removed=()):
    """Validate exit before switching; cleanup follows successful target load."""
    if choice == '取消':
        return False
    worker, analysis = state.get('worker'), state.get('analysis_process')
    from .run_ownership import run_owner
    if ((worker and worker.is_alive()) or (analysis and analysis.poll() is None) or
            (state.get('output') and run_owner(state['output'])['active'])):
        raise ValueError('当前会话有活动计算或分析；请在完成或取消后切换工作上下文。')
    from .ui_state import read_only_guard
    if reason := read_only_guard(root, state):
        if not create_session and choice == '保留为未保存会话后切换':
            # A read-only duplicate may leave for a fresh/recovered session,
            # but must not publish its local state over the active editor.
            return True
        raise ValueError(reason)
    if choice == '保存后切换':
        save_current_project(root, state, name=state.get('project_save_name', ''),
                             attachment_additions=attachment_additions, confirmed_removed=confirmed_removed)
    # Preserve the complete outgoing view under its own session ID. Merely
    # retaining numerical files would lose pending settings and the return path.
    if state.get('session_workspace'):
        from .ui_state import persist_session_state
        from .project_storage import new_session
        state['project_working_set'] = working_components(state)
        persist_session_state(root, state, expected_revision=state.get('state_revision', 0))
        if not create_session:
            return True
        previous = dict(state)
        session = new_session(root)
        state.update(session_workspace=str(session), output=str(session / 'runs' / 'main'))
        for key in ('state_revision', 'state_persistence_session', 'ui_persistence_signature'):
            state.pop(key, None)
        state['_switch_previous_state'] = previous
        state['_switch_new_session'] = str(session)
    elif create_session:
        from .project_storage import new_session
        previous = dict(state)
        session = new_session(root)
        state.update(session_workspace=str(session), output=str(session / 'runs' / 'main'),
                     _switch_previous_state=previous, _switch_new_session=str(session))
    return True
