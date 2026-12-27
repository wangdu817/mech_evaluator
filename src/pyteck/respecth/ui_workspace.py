"""Choose the data workspace before the GUI writes any user files."""
import json
import os
from pathlib import Path
import uuid
import threading

import streamlit as st

WORKSPACE_ENV = 'PYTECK_WORKSPACE'
_WORKSPACE_LOCK = threading.RLock()


def workspace_preferences():
    # Small launcher preference only: numerical/user artifacts stay in the
    # explicitly selected workspace. No scan of previous workspace contents.
    configured = os.environ.get('PYTECK_PREFERENCES_FILE')
    if configured:
        return Path(configured).expanduser().resolve()
    # AppTest and other pytest-based checks must not modify the user's history.
    # An explicit override remains useful for fixture-based preference tests.
    if os.environ.get('PYTEST_CURRENT_TEST'):
        import hashlib
        import tempfile
        identity = os.environ['PYTEST_CURRENT_TEST'].split(' (')[0]
        token = hashlib.sha256(identity.encode()).hexdigest()[:20]
        return Path(tempfile.gettempdir()) / 'pyteck-test-preferences' / str(os.getpid()) / token / 'recent.json'
    base = Path(os.environ.get('LOCALAPPDATA', Path.home() / '.local' / 'state'))
    return base / 'PyTeCK' / 'recent-workspaces.json'


def recent_workspaces(preferences=None):
    path = Path(preferences) if preferences else workspace_preferences()
    try:
        values = json.loads(path.read_text(encoding='utf-8'))['directories']
        if not isinstance(values, list):
            return []
        return list(dict.fromkeys(p for p in values if isinstance(p, str) and Path(p).is_absolute()))[:8]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def remember_workspace(directory, preferences=None):
    from .atomic_io import atomic_json
    path = Path(preferences) if preferences else workspace_preferences()
    value = str(Path(directory).resolve())
    directories = [value] + [p for p in recent_workspaces(path) if p != value]
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, {'directories': directories[:8]})


def _choose_recent():
    value = st.session_state.get('recent_workspace_choice')
    if value:
        st.session_state['workspace_path_input'] = value


def initialize_workspace(value):
    with _WORKSPACE_LOCK:
        return _initialize_workspace(value)


def _initialize_workspace(value):
    if not value.strip():
        raise ValueError('请填写项目保存位置的完整路径。')
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError('请使用完整的绝对路径。')
    path = path.resolve()
    if path.exists() and not path.is_dir():
        raise ValueError('所选路径是文件，请选择文件夹。')
    # A service can move to another directory only after its previous workspace
    # has no live browser owner or numerical work. Workers inherit this binding.
    active = os.environ.get(WORKSPACE_ENV)
    if active and Path(active).resolve() != path:
        from .ui_state import active_viewer_leases
        from .cache_maintenance import busy_reasons
        if active_viewer_leases(active) or busy_reasons(active):
            raise ValueError('另一工作目录仍有打开的工作页面或运行任务。请关闭该页面、结束任务后再切换目录。')
    from .workspace_access import managed_root
    if managed_root(path) == path:
        os.environ[WORKSPACE_ENV] = str(path)
        return path
    path.mkdir(parents=True, exist_ok=True)
    probe = path / ('.write-check-' + uuid.uuid4().hex)
    try:
        with probe.open('x', encoding='utf-8') as stream:
            stream.write('ok')
    finally:
        probe.unlink(missing_ok=True)
    marker = path / '.pyteck-workspace.json'
    if not marker.exists():
        with marker.open('x', encoding='utf-8') as stream:
            json.dump({'schema_version': 2, 'application': 'pyteck-respecth',
                       'workspace_id': uuid.uuid4().hex}, stream)
    os.environ[WORKSPACE_ENV] = str(path)
    return path


def select_workspace():
    if not st.session_state.get('workspace_root'):
        st.subheader('1 · 选择工作目录')
        st.caption('先选择项目和临时会话所在的目录。实验 XML 和机理文件可以存放在其他位置。')
        default = os.environ.get(WORKSPACE_ENV, str(Path.home() / 'PyTeCK-projects'))
        recent = recent_workspaces()
        if recent:
            st.selectbox('最近使用的工作目录', [''] + recent,
                         format_func=lambda p: p or '手动填写新目录',
                         key='recent_workspace_choice', on_change=_choose_recent)
        value = st.text_input('工作目录（完整文件夹路径）', default, key='workspace_path_input')
        if st.button('使用此工作目录', type='primary', key='select_workspace'):
            try:
                root = initialize_workspace(value)
                try:
                    remember_workspace(root)
                except OSError:
                    pass  # A read-only install must not prevent workspace use.
                st.session_state['workspace_root'] = str(root)
                st.session_state['workspace_notice'] = f'项目保存位置已设置：{root}'
                st.rerun()
            except (OSError, ValueError) as error:
                st.error(f'无法使用该位置：{error}')
        st.stop()
    root = Path(st.session_state['workspace_root'])
    bound = os.environ.get(WORKSPACE_ENV)
    if bound and Path(bound).resolve() != root.resolve():
        st.error('工作目录已在其他页面切换。请重新打开页面并选择工作目录。')
        st.stop()
    os.environ[WORKSPACE_ENV] = str(root)
    st.sidebar.caption(f'工作目录：{root}')
    notice = st.session_state.pop('workspace_notice', None)
    if notice:
        st.success(notice)
    return root
