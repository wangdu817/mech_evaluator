"""Native Streamlit controls backed by the same YAML used by the CLI."""
from copy import deepcopy
import json


def invalidate_prepared(state):
    for key in ("checked_text", "checked_mechanisms", "prepared_cases", "prepared_count",
                "precheck_report", "run_config", "workload_signature", "workload_preview", "checked_signature", "confirmed_signature"):
        state.pop(key, None)
    state.pop("confirmed", None)


def solver_from_controls(state, prefix):
    solver = deepcopy(state.get("backend_solver_draft", {"verify": True}))
    solver["backend"] = state.get(prefix + "backend", solver.get("backend", "cantera"))
    if solver["backend"] == "chemkin":
        options = {"max_workers": int(state.get(prefix + "workers", 1)),
                   "timeout_seconds": float(state.get(prefix + "timeout", 1800))}
        for key in ("version", "ansys_dir"):
            value = str(state.get(prefix + key, "")).strip()
            if value:
                options[key] = value
        solver["chemkin"] = options
    else:
        solver.pop("chemkin", None)
    return solver


def apply_controls(prefix):
    import streamlit as st
    from .yaml_io import load_yaml
    from .ui_state import apply_config
    solver = solver_from_controls(st.session_state, prefix)
    st.session_state["backend_solver_draft"] = solver
    data = load_yaml(st.session_state.get("config_text", "")) or {}
    if data:
        data["solver"] = solver
        apply_config(st.session_state, data)
    else:
        invalidate_prepared(st.session_state)
    st.session_state.pop("chemkin_doctor_result", None)


def render_backend_controls(data, *, prefix="backend_", disabled=False):
    import streamlit as st
    solver = deepcopy(data.get("solver", st.session_state.get("backend_solver_draft", {"verify": True})))
    signature = json.dumps(solver, sort_keys=True, default=str)
    # Streamlit session state can outlive a widget (for example after
    # switching between the configuration and run tabs).  The source marker
    # may therefore survive while one of the prefixed controls was removed.
    # Rehydrate the complete control set whenever any required key is absent.
    required = ("backend", "version", "ansys_dir", "workers", "timeout")
    source_changed = st.session_state.get(prefix + "source") != signature
    if (source_changed
            or any(prefix + key not in st.session_state for key in required)):
        options = solver.get("chemkin", {})
        defaults = {prefix + "source": signature,
            prefix + "backend": solver.get("backend", "cantera"),
            prefix + "version": str(options.get("version", "")),
            prefix + "ansys_dir": options.get("ansys_dir", ""),
            prefix + "workers": options.get("max_workers", 1),
            prefix + "timeout": float(options.get("timeout_seconds", 1800))}
        # Assign each key independently.  This also repairs sessions where a
        # widget key was removed by Streamlit between reruns.
        for key, value in defaults.items():
            # Do not replace an already submitted widget value during a
            # rerun; only repair genuinely missing keys.
            if source_changed or key not in st.session_state:
                st.session_state[key] = value
        # The source signature is metadata and should always follow the
        # current YAML even when the widget values were submitted this run.
        st.session_state[prefix + "source"] = signature
        st.session_state["backend_solver_draft"] = solver
    # Unknown YAML options remain visible in the editor and are rejected by precheck.
    backend = st.session_state.get(prefix + "backend", solver.get("backend", "cantera"))
    for key, value in (("backend", backend), ("version", ""), ("ansys_dir", ""),
                       ("workers", 1), ("timeout", 1800.0)):
        if prefix + key not in st.session_state:
            st.session_state[prefix + key] = value
    choices = ["cantera", "chemkin"] + ([backend] if backend not in {"cantera", "chemkin"} else [])
    st.selectbox("求解器", choices, key=prefix + "backend", disabled=disabled,
                 format_func=lambda value: {"cantera": "Cantera", "chemkin": "Ansys Chemkin（PyChemkin）"}.get(value, value),
                 on_change=apply_controls, args=(prefix,))
    if st.session_state.get(prefix + "backend", backend) == "chemkin":
        with st.expander("Chemkin 运行设置", expanded=True):
            st.text_input("Chemkin 版本号（留空自动发现，如 252）", key=prefix + "version", disabled=disabled,
                          on_change=apply_controls, args=(prefix,))
            st.text_input("Ansys 安装的 ANSYS 目录（可选）", key=prefix + "ansys_dir", disabled=disabled,
                          on_change=apply_controls, args=(prefix,))
            st.number_input("Chemkin 最大并行工况数", min_value=1, step=1, key=prefix + "workers", disabled=disabled,
                            on_change=apply_controls, args=(prefix,))
            st.number_input("单工况超时（秒）", min_value=1.0, step=60.0, key=prefix + "timeout", disabled=disabled,
                            on_change=apply_controls, args=(prefix,))
            st.caption("需要本机 Chemkin 和可用许可证；切换后请重新预检查。")
            if st.button("检测 Chemkin 环境", key=prefix + "doctor", disabled=disabled):
                from .backends.environment import doctor
                with st.spinner("检测安装、原生接口及许可证…"):
                    try:
                        st.session_state["chemkin_doctor_result"] = doctor(solver_from_controls(st.session_state, prefix).get("chemkin", {}), timeout=30)
                    except Exception as error:
                        st.session_state["chemkin_doctor_result"] = {"available": False, "reason": str(error)}
            report = st.session_state.get("chemkin_doctor_result")
            if report:
                (st.success if report.get("available") else st.error)(report.get("reason") or ("Chemkin 环境就绪" if report.get("available") else "Chemkin 环境不可用"))
                st.json(report)
    return solver_from_controls(st.session_state, prefix)


def backend_caption(config):
    solver = config.get("solver", {})
    if solver.get("backend", "cantera") == "chemkin":
        return f"求解器：Ansys Chemkin · 最大并行 {solver.get('chemkin', {}).get('max_workers', 1)}"
    return "求解器：Cantera"
