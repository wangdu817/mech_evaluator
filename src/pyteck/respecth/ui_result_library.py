"""Current project progress feedback."""
import json
from pathlib import Path
import streamlit as st


def invalidate_catalog(root=None):
    return None

def render_global_context():
    # Component identity can include a large in-memory result. Only evaluate it
    # on app reruns, never on the lightweight automatic progress ticks.
    from .ui_state import dirty_components
    _render_global_progress(bool(dirty_components(st.session_state)))


@st.fragment(run_every='3s')
def _render_global_progress(dirty):
    """Poll progress and load the newly launched run once it finishes."""
    output = st.session_state.get('output')
    if not output:
        return
    try:
        progress = json.loads((Path(output) / 'progress.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    status = progress.get('status', '未知')
    done, total = progress.get('completed_cases', 0), progress.get('total_cases', 0)
    if (status in {'completed', 'cancelled', 'failed'}
            and st.session_state.get('auto_load_run_output') == output):
        st.session_state.pop('auto_load_run_output', None)
        st.session_state['pending_result_output'] = output
        st.rerun()
    if status == 'running':
        st.caption(f'后台任务运行中 · 已处理 {done}/{total}；切换页面不停止计算。')
        if st.button('查看运行', key='global_view_run'):
            st.session_state['pending_main_page'] = 'run'
            st.rerun()
    elif total:
        source = st.session_state.get('loaded_output')
        if not source or Path(source).resolve() != Path(output).resolve():
            st.caption(f'新批次状态：{status} · 已处理 {done}/{total}；当前查看成果保持不变。')
            allowed = not dirty or st.checkbox('保留临时成果并查看新结果', key='global_allow_results')
            if st.button('查看新结果', key='global_view_results', disabled=not allowed):
                st.session_state['pending_result_output'] = output
                st.rerun()
