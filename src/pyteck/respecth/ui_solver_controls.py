"""Advanced Cantera solver controls for the run page."""
from copy import deepcopy


def update_solver_options(data, options):
    from .models import DEFAULT_SOLVER
    from .solver_options import REACTOR_NET_DEFAULTS
    from .backends.config import validate_backend_config
    result = deepcopy(data)
    solver = result.setdefault('solver', {})
    defaults = {**DEFAULT_SOLVER, **REACTOR_NET_DEFAULTS, 'linear_solver': 'dense',
                'ignition_write_interval': 0.0}
    solver.pop('verify', None)
    for key, value in options.items():
        if key == 'verify':
            continue
        if value != solver.get(key, defaults[key]):
            solver[key] = value
    validate_backend_config(solver, result.get('dataset_configs', {}))
    return result


def render_solver_advanced_controls(configured_data, disabled=False, *, show_numerics=True):
    import streamlit as st
    from .models import DEFAULT_SOLVER
    from .ui_state import apply_config

    with st.expander('求解器高级选项', expanded=False):
        solver = configured_data.get('solver', {})
        if solver.get('backend', 'cantera') != 'cantera':
            st.info('这些选项适用于 Cantera 后端。')
            return
        defaults = {'linear_solver': 'dense', 'rtol': DEFAULT_SOLVER['rtol'],
                    'atol': DEFAULT_SOLVER['atol'], 'ignition_write_interval': 0.0}
        current = {key: solver.get(key, value) for key, value in defaults.items()}
        context = [current, show_numerics]
        if st.session_state.get('task_advanced_context') != context:
            st.session_state['task_advanced_context'] = context
            st.session_state.pop('task_pending_solver', None)
            for key in current:
                st.session_state.pop('task_advanced_' + key, None)
        with st.container():
            options = {}
            options['linear_solver'] = st.selectbox('Cantera 求解方式',
                ['dense', 'adaptive_preconditioned'],
                index=['dense', 'adaptive_preconditioned'].index(current['linear_solver']),
                format_func=lambda value: {'dense': '直接求解',
                    'adaptive_preconditioned': '自适应预条件（AdaptivePreconditioner）'}[value],
                key='task_advanced_linear_solver', disabled=disabled, persist_state='session',
                help='适用于点火、JSR、PFR 和时间轨迹反应器。火焰使用自身的一维求解器。')
            for key, label in ([('rtol', '相对容差 rtol'), ('atol', '绝对容差 atol')] if show_numerics else []):
                options[key] = st.number_input(label, min_value=1e-30,
                    value=float(current[key]),
                    key='task_advanced_' + key, format='%.3e', disabled=disabled, persist_state='session')
            options['ignition_write_interval'] = st.number_input('着火完整状态保存间隔（秒，0 为自动）',
                min_value=0.0, value=float(current['ignition_write_interval']), format='%.3e',
                key='task_advanced_ignition_write_interval', disabled=disabled, persist_state='session',
                help='自动按计算时间窗的 1/2000 保存完整状态，并保留着火峰附近状态。着火目标信号逐积分步记录。')
            pending = {key: value for key, value in options.items() if value != current[key]}
            if not disabled:
                st.session_state['task_pending_solver'] = pending
            submitted = st.button('应用求解器设置', disabled=disabled)
            reset_tolerances = st.button('恢复 Cantera 默认容差', disabled=disabled)
        if submitted or reset_tolerances:
            try:
                if reset_tolerances:
                    options = {key: DEFAULT_SOLVER[key] for key in ('rtol', 'atol')}
                revised = update_solver_options(configured_data, options)
                apply_config(st.session_state, revised)
                st.session_state.pop('task_pending_solver', None)
                if reset_tolerances:
                    st.session_state.pop('task_advanced_context', None)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()


