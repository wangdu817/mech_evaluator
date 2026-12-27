"""Type-aware task settings, preserving the configured scientific defaults."""
from copy import deepcopy
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=256)
def _experiment_kind(path, mtime, size):
    from .reader import load_experiment
    return load_experiment(path).kind


def selected_kinds(data, root):
    kinds = set()
    for value in data.get('datasets', []):
        path = (Path(root) / value).resolve()
        try:
            stat = path.stat()
            kinds.add(_experiment_kind(str(path), stat.st_mtime_ns, stat.st_size))
        except (OSError, ValueError):
            continue
    return kinds


def update_numerics(data, rtol, atol, verify=None):
    result = deepcopy(data)
    result.setdefault('solver', {}).update(rtol=float(rtol), atol=float(atol))
    result['solver'].pop('verify', None)
    return result


def render_task_controls(configured_data, root, disabled=False):
    import streamlit as st
    from .grid_controls import render_grid_controls
    from .profile_inputs import render_profile_controls
    from .models import DEFAULT_SOLVER
    from .ui_state import apply_config

    if disabled:
        st.caption('任务运行中，任务配置只读。')
        return
    kinds = selected_kinds(configured_data, root)
    if kinds:
        st.caption('本次实验类型：' + '、'.join(sorted(kinds)))
    state = st.session_state
    previous_target = state.get('task_grid_target')
    if (previous_target is not None and state.get('grid_mechanism_target') != previous_target
            and 'grid' in pending_task_settings(state, configured_data, grid_target=previous_target)):
        state['grid_mechanism_target'] = previous_target
        st.info('请先应用或放弃当前机理的加密设置。')
    render_grid_controls(configured_data, root)
    state['task_grid_target'] = state.get('grid_mechanism_target')
    render_profile_controls(configured_data, kinds=kinds, disabled=disabled)
    with st.expander('求解容差'):
        solver = configured_data.get('solver', {})
        numeric_context = (solver.get('rtol', DEFAULT_SOLVER['rtol']), solver.get('atol', DEFAULT_SOLVER['atol']))
        if tuple(st.session_state.get('task_numeric_context') or ()) != numeric_context:
            st.session_state['task_numeric_context'] = numeric_context
            for key, value in zip(('task_rtol','task_atol'),numeric_context):
                st.session_state[key] = value
            st.session_state['task_numeric_edit'] = None
        with st.container():
            rtol = st.number_input('相对容差 rtol', min_value=1e-16,
                value=float(solver.get('rtol', DEFAULT_SOLVER['rtol'])), key='task_rtol', format='%.3e', disabled=disabled)
            atol = st.number_input('绝对容差 atol', min_value=1e-30,
                value=float(solver.get('atol', DEFAULT_SOLVER['atol'])), key='task_atol', format='%.3e', disabled=disabled)
            pending = (rtol != float(solver.get('rtol', DEFAULT_SOLVER['rtol'])) or atol != float(solver.get('atol', DEFAULT_SOLVER['atol'])))
            st.session_state['task_numeric_edit'] = {'rtol':rtol,'atol':atol} if pending else None
            if pending: st.info('数值设置有待应用修改。')
            if st.button('应用数值设置', disabled=disabled or not pending):
                apply_config(st.session_state, update_numerics(configured_data, rtol, atol))
                st.session_state['task_numeric_edit'] = None
                st.rerun()


def pending_task_settings(state, data, *, grid_target=None):
    """Read the existing immediate widgets before any navigation or execution."""
    from .grid_controls import SCANS
    edits = {}
    if state.get('task_numeric_edit'):
        edits['numerics'] = state['task_numeric_edit']
    if state.get('task_pending_solver'):
        edits['solver'] = state['task_pending_solver']
    policy = state.get('ignition_policy_source')
    if policy is not None and 'ignition_fallback_enabled' in state:
        current = 'temperature_gradient' if state['ignition_fallback_enabled'] else 'none'
        if current != policy:
            edits['ignition'] = current
    if state.get('grid_controls_source') and 'grid_enabled_input' in state:
        target = grid_target if grid_target is not None else state.get('grid_mechanism_target')
        entry = next((m for m in data.get('mechanisms', []) if m['id'] == target), None)
        options = entry.get('grid', data.get('grid', {})) if entry else data.get('grid', {})
        enabled = state['grid_enabled_input']
        by_step = state.get('grid_mode_input') == '变量间隔'
        steps = {name: state.get('grid_step_' + name, default) * factor
                 for name, _, factor, default in SCANS}
        count = state.get('grid_count_input', 100)
        mode_changed = by_step != (options.get('mode') == 'step')
        values_changed = (any(state.get('grid_step_' + name, default) !=
            float(options.get('steps', {}).get(name, options.get('step', default * factor))) / factor
            for name, _, factor, default in SCANS) if by_step else count != options.get('points', 100))
        if enabled != options.get('enabled', False) or (enabled and (mode_changed or values_changed)):
            grid = {**options, 'enabled': enabled, 'mode': 'step' if by_step else 'count'}
            grid.update({'steps': steps} if by_step else {'points': count})
            edits['grid'] = (entry['id'] if entry else None, grid)
    return edits


def apply_task_settings(data, edits):
    from .ui_solver_controls import update_solver_options
    result = update_solver_options(data, edits.get('solver', {}))
    result.setdefault('solver', {}).update(edits.get('numerics', {}))
    if 'ignition' in edits:
        result['solver']['ignition_fallback'] = edits['ignition']
    if 'grid' in edits:
        target, grid = edits['grid']
        if target is None:
            result['grid'] = grid
            for entry in result.get('mechanisms', []):
                entry.pop('grid', None)
        else:
            next(entry for entry in result['mechanisms'] if entry['id'] == target)['grid'] = grid
    return result
