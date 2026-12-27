"""Resume this tab on reload without adopting a session in a newly opened tab."""
import os
from pathlib import Path
from threading import RLock
from weakref import WeakKeyDictionary

import streamlit as st


_TAB_JS = """
export default function({data, parentElement, setStateValue}) {
  const storageKey = 'pyteck.currentTabSession.v1';
  if (data?.mode === 'bind') {
    try {
      const value = JSON.stringify({workspace: data.workspace, session_id: data.session_id});
      if (sessionStorage.getItem(storageKey) !== value) sessionStorage.setItem(storageKey, value);
    } catch (_) { /* Browser storage may be disabled; manual recovery remains available. */ }
    return;
  }
  const marker = parentElement.querySelector('#tab-context');
  if (!marker || marker.dataset.sent) return;
  marker.dataset.sent = 'yes';
  const navigation = performance.getEntriesByType('navigation')[0]?.type || 'navigate';
  let stored = null;
  try {
    stored = JSON.parse(sessionStorage.getItem(storageKey) || 'null');
    // window.open may copy sessionStorage. A new navigation must not inherit
    // the opener's task, nor begin resuming it if this new page is reloaded.
    if (navigation === 'navigate') sessionStorage.removeItem(storageKey);
  } catch (_) { stored = null; }
  setStateValue('page', {navigation, stored});
}
"""
_COMPONENTS = WeakKeyDictionary()
_COMPONENT_LOCK = RLock()


def _tab_component():
    # Register once per runtime, including isolated AppTest runtimes. Merely
    # importing the backend validator must not register against a bare runtime.
    from streamlit.runtime import Runtime
    runtime = Runtime.instance()
    with _COMPONENT_LOCK:
        if runtime not in _COMPONENTS:
            _COMPONENTS[runtime] = st.components.v2.component('pyteck_tab_context',
                html='<span id="tab-context" hidden></span>', js=_TAB_JS)
        return _COMPONENTS[runtime]


def restore_tab_context(state, context, root, identity):
    """Validate a tab hint against the bound workspace and durable server state."""
    from .ui_state import (load_durable_state, state_path, restore_session_state,
                           active_session_writer)
    from .run_ownership import restore_run_state
    if not root or not isinstance(context, dict) or context.get('navigation') not in {'reload', 'back_forward'}:
        return False
    stored = context.get('stored')
    if not isinstance(stored, dict) or not identity or stored.get('session_id') != identity:
        return False
    root = Path(root).resolve()
    if not isinstance(stored.get('workspace'), str) or Path(stored['workspace']).resolve() != root:
        return False
    try:
        candidate = load_durable_state(state_path(root, identity), workspace_root=root)
        session = Path(candidate.get('session_workspace', '')) if candidate else None
        if session is None or session.name != identity or not (session/'session.json').is_file():
            return False
        restored = restore_session_state(root, state, allow_legacy=False, session_id=identity)
    except (OSError, ValueError, TypeError):
        return False
    if not restored:
        return False
    state.update(workspace_root=str(root), workspace_home_done=True,
                 startup_recovery_done=True, startup_restored=True,
                 result_view_restored=False)
    if active_session_writer(root, state['session_workspace'], state.get('viewer_id')):
        state['session_writer_conflict'] = True
    active = restore_run_state(state, state.get('output'))
    state['page_resume_notice'] = '已恢复当前会话，已连接正在运行的任务。' if active else '已恢复当前会话。'
    return True


def restore_refreshed_page():
    """Run before directory selection. Only the browser can distinguish reloads."""
    state = st.session_state
    if state.get('page_context_checked') or state.get('workspace_root'):
        return
    identity = st.query_params.get('pyteck_session')
    if not identity:
        state['page_context_checked'] = True
        return
    result = _tab_component()(key='page_reload_probe', data={'mode':'read'},
                          default={'page':None}, on_page_change=lambda:None, height=0)
    if result.page is None:
        st.info('正在打开页面，请稍候…')
        st.stop()
    state['page_context_checked'] = True
    restore_tab_context(state, result.page, os.environ.get('PYTECK_WORKSPACE'), identity)


def remember_current_tab(root):
    session = st.session_state.get('session_workspace')
    if session:
        _tab_component()(key='page_tab_binding', data={'mode':'bind',
            'workspace':str(Path(root).resolve()), 'session_id':Path(session).name}, height=0)
