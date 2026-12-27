"""Project controls for saving the draft and explicit result attachments."""
import hashlib
import json
from pathlib import Path
import streamlit as st


def render_switch_choice(root, *, key):
    from .ui_state import dirty_components
    if not dirty_components(st.session_state):
        return '清除未保存内容后切换'
    return st.selectbox('当前项目', ['取消', '保存后切换', '清除未保存内容后切换'], key=key)


def _clear(root):
    from .project_lifecycle import clear_current_project
    from .ui_state import persist_session_from_streamlit
    try:
        clear_current_project(root, st.session_state)
        persist_session_from_streamlit(root)
        st.session_state.pop('project_action_error', None)
    except (OSError, ValueError) as error:
        st.session_state['project_action_error'] = str(error)


def _attachment_choices(state):
    from .project_actions import _analysis_candidates, _has_saveable_results, _inside
    from .project_repository import _analysis_id, _source_id, pin_revision, revision_info

    saved = {}
    if project := state.get('active_project_directory'):
        with pin_revision(project) as revision:
            saved = revision_info(revision)
    existing = saved.get('attachments', [])
    identities = set(saved.get('attachment_sources', {}).values())
    candidates = {}
    workspace = state.get('session_workspace')
    working = state.get('project_working_set') or {}
    # The owned output is also a migration candidate for restored sessions.
    # Nothing enters the transaction until its displayed ID is selected.
    outputs = dict.fromkeys([*working.get('run_candidates', []), state.get('output')])
    for output in outputs:
        if not _inside(output, workspace):
            continue
        path = Path(output).resolve()
        marker = path / 'manifest.json'
        if not marker.is_file() or not _has_saveable_results(path):
            continue
        record = json.loads(marker.read_text(encoding='utf-8'))
        identity = _source_id(path, record)
        if record.get('status') == 'running':
            from .live_snapshot import _records
            from .ui_state import semantic_signature
            identity += '-' + semantic_signature(_records(path, record))[:12]
        key = f'runs/{identity}'
        if key not in existing and identity not in identities:
            candidates[key] = str(path)
    analyses = _analysis_candidates(state, {'analyses': working.get('analyses', [])}, None)
    for value in analyses:
        if _inside(value, workspace):
            identity = _analysis_id(Path(value))
            if identity not in identities:
                candidates[f'analysis/{identity}'] = value
    comparison = state.get('analysis_comparison_view')
    if comparison and _inside(comparison[0], workspace):
        from .project_repository import _fingerprint
        path = Path(comparison[0])
        identity = hashlib.sha256(json.dumps(_fingerprint(path), sort_keys=True).encode()).hexdigest()[:20]
        if identity not in identities:
            candidates[f'comparisons/{identity}'] = str(path)
    with st.expander('保存附件差异', key='project_attachment_summary'):
        st.caption('保留的附件以已保存版本为准；请选择本次新增或移除。')
        if candidates:
            additions = st.multiselect('新增附件', list(candidates), key='project_add_attachments')
        else:
            additions = []
            st.caption('暂无可新增的已提交成果。')
        if existing:
            removals = st.multiselect('拟移除的已保存附件', existing, key='project_remove_attachments')
            st.write('保存后保留', [key for key in existing if key not in removals])
        else:
            removals = []
        confirmation = (state.get('active_project_id'), state.get('active_project_revision_id'),
                        sorted(removals))
        approved = not removals or st.checkbox('确认移除所列附件', key='project_confirm_removals_' +
            hashlib.sha256(repr(confirmation).encode()).hexdigest()[:12])
    return {key: candidates[key] for key in additions}, removals, approved


def render_project_controls(root):
    from .project_actions import save_current_project, open_project, switch_permission
    from .project_repository import list_projects
    from .ui_state import persist_session_from_streamlit
    state = st.session_state
    state['project_explicit_attachments'] = True
    if state.get('project_load_success'):
        st.success(state.pop('project_load_success'))
    def current_name():
        return state.get('active_project_name') or (state.get('project_save_name', '').strip() or '未命名项目') + '（未保存）'
    current = st.sidebar.empty()
    current.caption('当前项目：' + current_name())
    with st.sidebar.expander('项目', expanded=True, key='project_controls', on_change='rerun') as panel:
        if not panel.open:
            return
        if not state.get('active_project_directory'):
            st.text_input('项目名称', key='project_save_name', persist_state='session')
        try:
            additions, removals, approved = _attachment_choices(state)
        except (OSError, ValueError, KeyError, TypeError) as error:
            st.warning(f'无法读取附件清单：{error}')
            additions, removals, approved = {}, (), False
        with st.container(horizontal=True):
            save = st.button('保存', key='project_save', type='primary', disabled=not approved)
            st.button('加载', key='project_load', on_click=lambda: state.update(project_load_open=not state.get('project_load_open', False)))
            clear = st.button('清除', key='project_clear',
                      help='结束当前项目并删除未保存结果和临时会话，保留已保存项目。')
        if clear:
            state['project_clear_pending'] = True
        if state.get('project_clear_pending'):
            st.warning('将删除当前临时会话中的未保存内容。')
            with st.container(horizontal=True):
                if st.button('确认清除', key='project_clear_confirm'):
                    _clear(root)
                    state.pop('project_clear_pending', None)
                    st.rerun()
                if st.button('取消', key='project_clear_cancel'):
                    state.pop('project_clear_pending', None)
                    st.rerun()
        if save:
            try:
                from .ui_progress import operation_progress
                with operation_progress('保存项目与所选附件变更') as progress:
                    save_current_project(root, state, name=state.get('project_save_name', ''),
                                         progress=progress, attachment_additions=additions,
                                         confirmed_removed=removals)
                current.caption('当前项目：' + current_name())
                st.success(state['project_notice'])
                if state.get('project_cleanup_pending'):
                    st.warning('当前内容已保存，部分旧文件暂被占用，将在下次保存时重试清理。')
                try:
                    persist_session_from_streamlit(root)
                except (OSError, ValueError) as error:
                    st.warning(f'项目已保存，会话信息待更新：{error}')
            except (OSError, ValueError, KeyError, TypeError) as error:
                st.error(str(error))
        if state.get('project_action_error'):
            st.error(state['project_action_error'])
        report = state.get('project_cleanup_report', {})
        if report.get('errors'):
            st.warning('部分临时数据未能清理：' + '；'.join(item['reason'] for item in report['errors']))
        if state.get('project_load_open'):
            projects = list_projects(root)
            if not projects:
                st.caption('暂无已保存项目')
                return
            choices = {str(row['directory']): row for row in projects}
            selected = st.selectbox('已保存项目', list(choices),
                format_func=lambda value: choices[value]['name'], key='project_load_choice')
            choice = render_switch_choice(root, key='project_load_switch')
            if st.button('加载所选项目', key='project_load_confirm', disabled=choice == '取消' or (choice == '保存后切换' and not approved)):
                try:
                    if switch_permission(state, choice, root, attachment_additions=additions,
                                         confirmed_removed=removals):
                        from .ui_progress import operation_progress
                        with operation_progress('加载项目') as progress:
                            open_project(root, state, selected, continue_project=True, progress=progress)
                        state['project_load_success'] = f"项目已加载：{state.get('active_project_name', choices[selected]['name'])}"
                        state['project_load_open'] = False
                        persist_session_from_streamlit(root)
                        st.rerun()
                except (OSError, ValueError, KeyError, TypeError) as error:
                    st.error(f'加载失败：{error}')


def render_project_figures():
    """A figures-only project can be viewed without a simulation manifest."""
    source=st.session_state.get('opened_project_directory')
    if not source: return False
    directory=Path(source)
    workspace=st.session_state.get('session_workspace')
    if workspace:
        import hashlib
        import shutil
        view=Path(workspace)/'project-figures'/hashlib.sha256(str(directory).encode()).hexdigest()[:12]
        if not view.exists():
            for path in directory.rglob('*.png'):
                if '.previews' in path.parts: continue
                target=view/path.relative_to(directory)
                target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(path,target)
                coordinates = path.with_suffix('.csv')
                if coordinates.is_file():
                    shutil.copy2(coordinates, target.with_suffix('.csv'))
                metadata = path.parent / 'figure_sources.json'
                if metadata.is_file() and not (target.parent / metadata.name).exists():
                    shutil.copy2(metadata, target.parent / metadata.name)
        directory=view
    groups=sorted({p.parent for p in directory.rglob('*.png') if '.previews' not in p.parts})
    if not groups: return False
    selected=st.selectbox('项目图表组',groups,format_func=lambda p:str(p.relative_to(directory)),key='project_figure_group')
    from .ui_figures import render_saved_figures
    render_saved_figures(selected)
    return True
