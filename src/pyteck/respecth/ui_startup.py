"""Resolve abandoned temporary work before starting a fresh project."""
import json
from pathlib import Path

import streamlit as st
import yaml


def render_workspace_home(root):
    """Choose work for a new opening; same-tab refreshes bypass this hub."""
    state = st.session_state
    if state.get('workspace_home_done'):
        return
    if state.get('startup_recovery_done') and state.get('session_workspace'):
        state['workspace_home_done'] = True
        return
    from .project_repository import list_projects
    from .project_storage import temporary_session_headers
    projects = list_projects(root)
    sessions = temporary_session_headers(root)
    if state.get('startup_cleanup_notice'):
        st.success(state.pop('startup_cleanup_notice'))
    st.subheader('2 · 选择要开始的工作')
    st.caption(f'当前工作目录：{root}')
    if st.button('重新选择工作目录', key='startup_change_workspace'):
        from .ui_state import viewer_lease_path
        if state.get('viewer_id'):
            viewer_lease_path(root, state['viewer_id']).unlink(missing_ok=True)
        keep = {key:state[key] for key in ('viewer_id', 'workspace_path_input') if key in state}
        state.clear()
        state.update(keep)
        st.query_params.pop('pyteck_session', None)
        st.rerun()
    options = ['新建项目', '加载项目', '临时会话与清理']
    mode = st.radio('接下来要做什么', options, horizontal=True, key='workspace_start_action')
    if mode == '新建项目':
        st.caption('开始空白项目，已有项目和临时会话继续保留。')
        if sessions:
            st.info(f'此目录还有 {len(sessions)} 个临时会话，可在“临时会话与清理”中恢复、保存或清理。')
        if st.button('开始新项目', key='startup_new', type='primary'):
            state.update(workspace_home_done=True, startup_recovery_done=True, startup_restored=True)
            st.query_params.pop('pyteck_session', None)
            st.rerun()
    elif mode == '加载项目':
        if not projects:
            st.info('此工作目录中暂无已保存项目。可以新建项目，或先查看临时会话。')
        else:
            choices = {str(row['directory']):row for row in projects}
            selected = st.selectbox('已保存项目', list(choices),
                format_func=lambda key: choices[key]['name'], key='startup_project_choice')
            if st.button('加载项目并开始', key='startup_open_project', type='primary'):
                try:
                    from .project_actions import new_work_session, open_project
                    from .ui_progress import operation_progress
                    st.info('正在加载项目，请稍候；完成后会自动进入项目。')
                    with operation_progress('加载项目') as progress:
                        if not state.get('session_workspace'):
                            new_work_session(root, state)
                        open_project(root, state, selected, continue_project=True, progress=progress)
                    state.update(workspace_home_done=True, startup_recovery_done=True, startup_restored=True)
                    state['project_load_success'] = f"项目已加载：{state.get('active_project_name', choices[selected]['name'])}"
                    from .ui_state import persist_session_from_streamlit
                    persist_session_from_streamlit(root)
                    st.rerun()
                except (OSError, ValueError, KeyError, TypeError) as error:
                    st.error(f'加载失败：{error}')
    else:
        if not sessions:
            st.info('此工作目录中没有临时会话。')
        else:
            state.pop('startup_recovery_done', None)
            render_startup_recovery(root, ignore_current=True, session_rows=sessions)
    st.stop()


def render_startup_recovery(root, *, ignore_current=False, session_rows=None):
    from .project_storage import temporary_session_headers
    from .session_maintenance import session_preview, delete_sessions
    from .ui_state import recover_session, state_path, active_session_writer, active_viewer_leases
    from .project_actions import save_current_project

    state = st.session_state
    if state.get('startup_cleanup_notice'):
        st.success(state.pop('startup_cleanup_notice'))
    if state.get('startup_recovery_done'):
        return
    current = state.get('session_workspace')
    if not ignore_current and current and Path(current).is_dir():
        state['startup_recovery_done'] = True
        return
    rows = temporary_session_headers(root) if session_rows is None else session_rows
    if not rows:
        state['startup_recovery_done'] = True
        st.info('此工作目录中没有临时会话。')
        return
    st.subheader('上次的临时会话')
    choices = {row['directory']: row for row in rows}
    busy = {entry.get('session_id') for entry in active_viewer_leases(root, max_age_seconds=30)
            if entry.get('viewer_id') != state.get('viewer_id')}
    def label(value):
        row = choices[value]
        return f"{row['name']} · {row['created']} · {Path(value).name[:8]}" + ('（其他页面正在使用）' if Path(value).name in busy else '')
    if state.get('startup_recovery_choice') not in choices:
        hint = st.query_params.get('pyteck_session')
        state['startup_recovery_choice'] = next((value for value in choices if Path(value).name == hint), next(iter(choices)))
    selected = st.selectbox('选择临时会话', list(choices),
        format_func=label,
        key='startup_recovery_choice')
    name = st.text_input('保存为项目的名称', key='startup_recovery_name')
    with st.container(horizontal=True):
        restore = st.button('恢复会话', key='startup_restore', type='primary', disabled=Path(selected).name in busy)
        save = st.button('保存后开始新项目', key='startup_save', disabled=not name.strip() or Path(selected).name in busy)
        discard = st.button('放弃并清理此会话', key='startup_discard', disabled=Path(selected).name in busy)
    if restore or save or discard:
        try:
            if discard:
                report = delete_sessions(root, [selected], confirmed=True)
                if report['skipped'] or report['errors']:
                    raise ValueError(str(report['skipped'] + report['errors']))
            else:
                if save:
                    with st.spinner('正在检查所选会话，请稍候…'):
                        preview = session_preview(root, [selected], view_id=state.get('viewer_id'))
                    if preview['blocked']:
                        raise ValueError('；'.join(item['reason'] for item in preview['blocked']))
                if active_session_writer(root, selected, state.get('viewer_id')):
                    raise ValueError('该会话正在其他视图中使用')
                if state_path(root, Path(selected).name).is_file():
                    recover_session(root, state, Path(selected).name)
                else:
                    session = Path(selected)
                    runs = sorted((session / 'runs').glob('*/manifest.json'),
                                  key=lambda p: p.stat().st_mtime_ns, reverse=True)
                    output = runs[0].parent if runs else session / 'runs/main'
                    config = json.loads(runs[0].read_text(encoding='utf-8')).get('config', {}) if runs else {}
                    state.update(session_workspace=selected, output=str(output),
                                 config_text=yaml.safe_dump(config, allow_unicode=True))
                if save:
                    save_current_project(root, state, name=name.strip())
                    report = delete_sessions(root, [selected], state=state, confirmed=True)
                    if report['skipped'] or report['errors']:
                        raise ValueError(str(report['skipped'] + report['errors']))
                    state.update(workspace_home_done=True, startup_recovery_done=True, startup_restored=True)
                else:
                    state['workspace_home_done'] = True
                    state['startup_recovery_done'] = True
                    state['result_view_restored'] = False
                    from .ui_state import persist_session_from_streamlit
                    persist_session_from_streamlit(root)
            st.rerun()
        except (OSError, ValueError, KeyError, TypeError) as error:
            st.error(str(error))
    with st.expander('批量清理临时会话'):
        idle_choices = [value for value in choices if Path(value).name not in busy]
        state['startup_cleanup_sessions'] = [value for value in state.get('startup_cleanup_sessions', []) if value in idle_choices]
        selected_many = st.multiselect('选择要清理的临时会话', idle_choices,
            format_func=label,
            key='startup_cleanup_sessions')
        st.caption('仅删除选中的空闲临时会话及其未保存内容，已保存项目保留。')
        if st.button('清理选中会话', disabled=not selected_many, key='startup_cleanup'):
            from .project_lifecycle import cleanup_idle_sessions
            report = cleanup_idle_sessions(root, viewer_id=state.get('viewer_id'), selected=selected_many)
            if report['errors'] or report['skipped']:
                st.error('部分会话未清理：' + '；'.join(item['reason'] for item in report['errors'] + report['skipped']))
            else:
                state['startup_cleanup_notice'] = f"已清理 {len(report['deleted'])} 个临时会话。"
                st.rerun()
    st.stop()
