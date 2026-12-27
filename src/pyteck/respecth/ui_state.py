"""GUI draft identities and explicit component save baselines.

These signatures coordinate the interface only; runner cache identities remain
the authority for numerical reuse.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timezone, timedelta
from contextlib import contextmanager
from functools import lru_cache

import yaml

from .workspace_locks import acquire, workspace_lock
from .workspace_protocol import WorkspaceError, WorkspaceLocked


STATE_SCHEMA_VERSION = 2
STATE_COMPONENT_KEYS = (
    'config_text', 'mechanism_entries', 'mechanism_list_yaml', 'input_datasets', 'input_extra', 'data_root',
    'input_run_ids', 'run_mechanism_ids', 'run_mechanism_options', 'output', 'session_workspace',
    'loaded_output', 'loaded_source_output', 'loaded_work_output',
    'opened_project_directory', 'analysis_directory', 'analysis_directories',
    'analysis_comparison_view', 'result_view', 'main_page',
    'saved_component_signatures', 'advanced_config_text',
    'advanced_config_baseline', 'score_text', 'figure_yaml',
    'active_project_id', 'active_project_directory', 'active_project_name',
    'active_project_revision_id', 'project_working_set',
    'latest_project_run',
    'auto_load_run_output',
    'checked_signature', 'checked_text', 'checked_mechanisms', 'prepared_count',
    'precheck_report', 'run_config', 'confirmation_context', 'confirmed',
    'selection_editing', 'selection_applied', 'selection_edit_error', 'selection_unknown',
    'selection_ui_config_text', 'pending_edit_page', 'data_scope_error',
    'ignition_policy_source', 'ignition_fallback_enabled',
)
STATE_CONTROL_PREFIXES = ('figure_', 'analysis_', 'task_', 'grid_')
STATE_RUNTIME_KEYS = {'analysis_process', 'analysis_cache_plan', 'analysis_cache_plan_signature',
                      'analysis_auto_selection', 'figure_progress', 'task_worker', 'analysis_start',
                      'analysis_cases_table'}
STATE_RUNTIME_PREFIXES = ('figure_xy_',)


def persistent_control(key):
    return key.startswith(STATE_CONTROL_PREFIXES) and key not in STATE_RUNTIME_KEYS and not key.startswith(STATE_RUNTIME_PREFIXES)


def new_viewer_id():
    """Return a stable per-browser-view identifier.

    It is deliberately independent of Streamlit's WebSocket/session state. The
    caller should persist it in the session envelope and use it for write-lock
    ownership checks. It is not a user or machine identity.
    """
    return uuid.uuid4().hex


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _json_safe(value):
    """Convert the small durable state subset to JSON-safe values.

    Runtime handles (queues, processes, Cantera objects) are intentionally
    omitted rather than stringified into misleading recovery data.
    """
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()
                if not callable(v) and not str(k).startswith('_')}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return None


def durable_state(state, *, viewer_id=None, expected_revision=None):
    """Build the versioned, restart-safe state envelope.

    This is the only state shape the UI should write to disk. It contains
    references and settings, never live worker objects or loaded numerical
    arrays. ``expected_revision`` is retained for optimistic write checks.
    """
    selected = {key: state[key] for key in STATE_COMPONENT_KEYS if key in state}
    for key in state:
        if persistent_control(key):
            try:
                json.dumps(state[key])
            except (TypeError, ValueError):
                continue
            selected[key] = state[key]
    session = state.get('session_workspace')
    return {
        'schema_version': STATE_SCHEMA_VERSION,
        'viewer_id': viewer_id or state.get('viewer_id') or new_viewer_id(),
        'revision': int(state.get('state_revision', 0)),
        'updated_utc': _utc_now(),
        'workspace_root': str(state['workspace_root']) if state.get('workspace_root') else None,
        'session_id': Path(session).name if session else None,
        'project_id': state.get('active_project_id'),
        'project_revision_id': state.get('active_project_revision_id'),
        'active_run_id': state.get('active_run_id'),
        'dirty_components': list(dirty_components(state)),
        'expected_revision': expected_revision,
        'state': _json_safe(selected),
    }


def restore_durable_state(payload, *, workspace_root=None):
    """Validate and extract durable state without trusting arbitrary paths.

    Unknown fields are ignored for forward compatibility. A malformed payload
    raises ``ValueError`` so callers can retain the current view and offer a
    clean session instead of partially applying corrupted state.
    """
    if not isinstance(payload, dict):
        raise ValueError('恢复状态不是对象')
    version = payload.get('schema_version', 1)
    if version not in (1, STATE_SCHEMA_VERSION):
        raise ValueError(f'不支持的恢复状态版本：{version!r}')
    data = payload.get('state', payload)
    if not isinstance(data, dict):
        raise ValueError('恢复状态缺少 state 对象')
    root = Path(workspace_root).resolve() if workspace_root else None
    restored = {key: value for key, value in data.items()
                if key in STATE_COMPONENT_KEYS or
                persistent_control(key)}
    for key in ('session_workspace', 'output', 'loaded_output', 'loaded_source_output',
                'loaded_work_output', 'opened_project_directory', 'analysis_directory'):
        value = restored.get(key)
        if not isinstance(value, str) or not value:
            continue
        if root:
            try:
                if not Path(value).expanduser().resolve().is_relative_to(root):
                    raise ValueError(f'恢复路径超出工作区：{value}')
            except OSError as error:
                raise ValueError(f'恢复路径不可用：{value}') from error
    if isinstance(restored.get('analysis_directories'), list) and root:
        for value in restored['analysis_directories']:
            if not isinstance(value, str) or not Path(value).resolve().is_relative_to(root):
                raise ValueError(f'恢复分析路径超出工作区：{value}')
    restored['viewer_id'] = str(payload.get('viewer_id') or new_viewer_id())
    restored['state_revision'] = int(payload.get('revision', 0))
    restored['active_project_id'] = payload.get('project_id')
    restored['active_project_revision_id'] = payload.get('project_revision_id')
    restored['active_run_id'] = payload.get('active_run_id')
    restored['restored_from_state'] = True
    if restored.get('checked_text') and restored.get('checked_signature'):
        selected = restored.get('run_mechanism_ids')
        try:
            old = precheck_signature(restored['checked_text'], selected, root, _include_retired_verify=True)
            current = precheck_signature(restored.get('config_text', ''), selected, root)
            if (restored['checked_signature'] == old
                    and precheck_signature(restored['checked_text'], selected, root) == current):
                restored['checked_signature'] = current
                if restored.get('confirmation_context') == old:
                    restored['confirmation_context'] = current
        except (ValueError, TypeError, yaml.YAMLError):
            pass
    if 'selection_editing' in restored:
        invalidate_precheck(restored)
    return restored


def state_path(root, session_id=None):
    """Return the canonical durable UI state path for a workspace."""
    base = Path(root).resolve() / '.pyteck' / 'state'
    if session_id:
        if not isinstance(session_id, str) or not session_id.replace('-', '').replace('_', '').isalnum():
            raise ValueError('会话身份无效')
        return base / 'sessions' / f'{session_id}.json'
    return base / 'session-state.json'


def legacy_state_paths(root):
    root = Path(root).resolve()
    return (state_path(root),)


def ensure_viewer_identity(state):
    """Assign a browser-view identity once per Streamlit session."""
    state.setdefault('viewer_id', new_viewer_id())
    return state['viewer_id']


def restore_session_state(root, state, *, allow_legacy=True, session_id=None):
    """Restore the most recent durable session into a mutable state mapping.

    The first valid file wins. A corrupt canonical file is not overwritten; the
    caller receives a warning in ``state_restore_error`` and may continue with
    a blank session. Runtime-only keys already in ``state`` are preserved.
    """
    ensure_viewer_identity(state)
    try:
        paths = ((state_path(root, session_id),) if session_id else
                 legacy_state_paths(root) if allow_legacy else (state_path(root),))
    except ValueError as error:
        state['state_restore_error'] = str(error)
        return None
    errors = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            restored = load_durable_state(path, workspace_root=root)
        except ValueError as error:
            errors.append(str(error))
            continue
        if restored:
            for key, value in restored.items():
                if key not in {'viewer_id'} and value is not None:
                    state[key] = value
            state['state_restore_source'] = str(path)
            if state.get('session_workspace'):
                state['state_persistence_session'] = Path(state['session_workspace']).name
            if errors:
                state['state_restore_warnings'] = errors
            return restored
    if errors:
        state['state_restore_error'] = errors[-1]
    return None


def persist_session_state(root, state, *, expected_revision=None):
    """Persist safe session metadata and touch a viewer lease.

    This function does not serialize Streamlit widgets, workers, queues or
    loaded numerical objects. It returns the written envelope for callers that
    need to update their in-memory revision.
    """
    viewer = ensure_viewer_identity(state)
    session_id = Path(state['session_workspace']).name if state.get('session_workspace') else viewer
    target = state_path(root, session_id)
    envelope = save_durable_state(target, state, viewer_id=viewer,
                                  expected_revision=expected_revision)
    state['state_revision'] = envelope['revision']
    state['state_restore_source'] = str(target)
    touch_viewer_lease(root, viewer, envelope['revision'], session_id=session_id)
    from .atomic_io import atomic_json
    atomic_json(Path(root) / '.pyteck/state/recent-session.json',
                {'schema_version': 1, 'session_id': session_id, 'updated_utc': _utc_now()})
    return envelope


def viewer_lease_path(root, viewer_id):
    if not isinstance(viewer_id, str) or not viewer_id.replace('-', '').replace('_', '').isalnum():
        raise ValueError('视图身份无效')
    return Path(root).resolve() / '.pyteck' / 'state' / 'viewers' / f'{viewer_id}.json'


def touch_viewer_lease(root, viewer_id, revision=0, *, session_id=None):
    from .workspace_access import require_writer
    require_writer(root)
    """Write a short-lived view lease for multi-tab conflict diagnostics."""
    from .atomic_io import atomic_json
    path = viewer_lease_path(root, viewer_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = _viewer_connection()
    atomic_json(path, {'schema_version': 1, 'viewer_id': viewer_id,
                       'revision': int(revision), 'session_id': session_id,
                       **connection,
                       'updated_utc': _utc_now()})
    return path


def _viewer_connection():
    """Record the live WebSocket identity separately from the durable session."""
    from streamlit.runtime.scriptrunner import get_script_run_ctx
    ctx = get_script_run_ctx(suppress_warning=True)
    return {'server_pid': os.getpid(), 'connection_id': ctx.session_id} if ctx else {}


def _viewer_disconnected(entry):
    """Only dismiss a lease when this server can confirm its disconnection."""
    server_pid = entry.get('server_pid')
    if server_pid and server_pid != os.getpid():
        import psutil
        try:
            return not psutil.pid_exists(int(server_pid))
        except (TypeError, ValueError):
            return False
    if server_pid != os.getpid() or not entry.get('connection_id'):
        return False
    from streamlit.runtime import Runtime
    if not Runtime.exists():
        return False
    return not Runtime.instance().is_active_session(entry['connection_id'])


def active_viewer_leases(root, *, max_age_seconds=300):
    """Return recent leases; stale leases are ignored but never deleted."""
    now = datetime.now(timezone.utc).timestamp()
    result = []
    base = Path(root).resolve() / '.pyteck' / 'state' / 'viewers'
    for path in base.glob('*.json') if base.is_dir() else ():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            stamp = datetime.fromisoformat(data['updated_utc']).timestamp()
            if now - stamp <= max_age_seconds and not _viewer_disconnected(data):
                result.append(data)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
    return result


def active_session_writer(root, session_dir, view_id=None):
    """Return a reason when another recent view owns an editing session."""
    identity = Path(session_dir).name
    others = [entry for entry in active_viewer_leases(root, max_age_seconds=30)
              if entry.get('session_id') == identity and entry.get('viewer_id') != view_id]
    return '其他浏览器视图正在编辑该会话' if others else None


def read_only_guard(root, state):
    """Return a user-facing reason when this view must not mutate its session."""
    session = state.get('session_workspace')
    if not session:
        return None
    if state.get('session_writer_conflict'):
        return '当前会话由其他浏览器视图编辑，已切换为只读'
    return active_session_writer(root, session, state.get('viewer_id'))


def heartbeat_session_lease(root, state=None):
    """Refresh the current view lease; safe to call on every lightweight rerun."""
    import streamlit as st
    state = st.session_state if state is None else state
    session = state.get('session_workspace')
    if not session:
        return None
    viewer = ensure_viewer_identity(state)
    if state.get('session_writer_conflict') or active_session_writer(root, session, viewer):
        state['session_writer_conflict'] = True
        return None
    revision = int(state.get('state_revision', 0))
    return touch_viewer_lease(root, viewer, revision, session_id=Path(session).name)


def lease_heartbeat_fragment(root):
    """Install a bounded 10-second lease heartbeat in a Streamlit page.

    The fragment emits no UI and never persists application state. It only
    keeps the editor lease alive while the page remains connected.
    """
    import streamlit as st

    @st.fragment(run_every='10s')
    def _heartbeat():
        try:
            heartbeat_session_lease(root)
        except (OSError, ValueError):
            # A disconnected/removed session becomes read-only on its next
            # normal rerun; heartbeat failure must not break the page.
            return
    _heartbeat()


def _query_session(st):
    value = st.query_params.get('pyteck_session')
    return value if isinstance(value, str) and value else None


def restore_session_into_streamlit(root):
    """Restore before widgets render; a URL identifies the refreshable session.

    Fresh tabs get independent sessions. The most recent durable session is
    offered explicitly in the project panel instead of silently adopted.
    Legacy state is restored only before the workspace has versioned sessions.
    """
    import streamlit as st
    state = st.session_state
    if state.get('startup_restored'):
        if state.get('session_writer_conflict') and not active_session_writer(
                root, state.get('session_workspace', ''), state.get('viewer_id')):
            # Reload the latest durable revision before allowing edits again.
            # A refresh must not permanently latch the transient conflict flag.
            identity = _query_session(st)
            restore_session_state(root, state, session_id=identity)
            state.pop('session_writer_conflict', None)
            state.pop('state_persistence_error', None)
        return None
    ensure_viewer_identity(state)
    identity = _query_session(st)
    if identity:
        result = restore_session_state(root, state, session_id=identity)
        if result and active_session_writer(root, state.get('session_workspace', identity), state['viewer_id']):
            # Optimistic version checks prevent overwrite even if the user
            # chooses to continue after an old refresh connection disappears.
            state['session_writer_conflict'] = True
        state['startup_restored'] = True
        return result
    state['startup_restored'] = True
    return None


def persist_session_from_streamlit(root):
    """Commit after a normal app run, with visible multi-view conflict handling."""
    import streamlit as st
    state = st.session_state
    session = state.get('session_workspace')
    if not session:
        return None
    identity = Path(session).name
    target = state_path(root, identity)
    reason = read_only_guard(root, state)
    if reason:
        state['session_writer_conflict'] = True
        state['state_persistence_error'] = reason
        st.warning(reason + '；此视图不写入恢复信息。请打开独立会话，或待其他视图停止编辑后重试。')
        return None
    state.pop('session_writer_conflict', None)
    expected = state.get('state_revision', 0)
    if state.get('state_persistence_session') != identity:
        expected = 0
        if target.is_file():
            try:
                expected = int(json.loads(target.read_text(encoding='utf-8')).get('revision', 0))
            except (OSError, ValueError, TypeError):
                expected = 0
        state['state_persistence_session'] = identity
    # Heartbeat even with no metadata changes; it is scoped to this view.
    touch_viewer_lease(root, ensure_viewer_identity(state), expected, session_id=identity)
    payload = durable_state(state)
    signature = semantic_signature(payload['state'])
    if signature == state.get('ui_persistence_signature'):
        return None
    try:
        envelope = persist_session_state(root, state, expected_revision=expected)
    except (OSError, ValueError) as error:
        state['state_persistence_error'] = str(error)
        st.warning(f'恢复信息暂未更新：{error}。当前内容仍在，请勿关闭后直接继续编辑同一会话。')
        return None
    state['ui_persistence_signature'] = signature
    state.pop('state_persistence_error', None)
    if _query_session(st) != identity:
        st.query_params['pyteck_session'] = identity
    return envelope


def recoverable_sessions(root):
    """List small state metadata; never load results or scan numerical files."""
    output = []
    for path in (Path(root) / '.pyteck/state/sessions').glob('*.json'):
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
            data = payload['state']
            directory = data.get('session_workspace')
            if directory and Path(directory).is_dir():
                output.append({'id': path.stem, 'directory': directory,
                               'updated_utc': payload['updated_utc'],
                               'project_id': payload.get('project_id'),
                               'name': data.get('active_project_name') or
                                   ('未保存会话 · ' + ' + '.join(
                                       entry.get('id', '') for entry in data.get('mechanism_entries', [])
                                       if isinstance(entry, dict))) .rstrip(' ·'),
                               'analysis_count': len(data.get('analysis_directories') or [])})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(output, key=lambda row: row['updated_utc'], reverse=True)


def recover_session(root, state, session_id):
    """Validate a complete recovery target before replacing the current state."""
    restored = load_durable_state(state_path(root, session_id), workspace_root=root)
    if not restored or not restored.get('session_workspace') or not Path(restored['session_workspace']).is_dir():
        raise ValueError('所选会话不存在或恢复信息不完整')
    viewer = ensure_viewer_identity(state)
    if active_session_writer(root, restored['session_workspace'], viewer):
        raise ValueError('其他浏览器视图正在编辑该会话，请先结束该视图的编辑')
    worker, analysis = state.get('worker'), state.get('analysis_process')
    if ((worker and worker.is_alive()) or (analysis and analysis.poll() is None)):
        raise ValueError('当前计算或分析尚未结束，不能切换恢复会话')
    if state.get('session_workspace') and not read_only_guard(root, state):
        persist_session_state(root, state, expected_revision=state.get('state_revision', 0))
    # All potentially failing reads/checks precede this point. Runtime and
    # widget state are removed so two sessions cannot be accidentally merged.
    keep = {key: state[key] for key in ('workspace_root', 'viewer_id', 'workspace_path_input')
            if key in state}
    for key in list(state):
        state.pop(key, None)
    state.update(keep)
    state.update({key: value for key, value in restored.items() if key != 'viewer_id'})
    state['startup_restored'] = True
    state['result_view_restored'] = False
    state['state_persistence_session'] = session_id
    touch_viewer_lease(root, viewer, restored['state_revision'], session_id=session_id)
    return restored




def load_durable_state(path, *, workspace_root=None):
    """Read a durable state file; malformed files are reported as recoverable.

    Returns ``None`` for a missing file. The caller decides whether to rename
    a malformed file to a quarantine name; this function never destroys it.
    """
    path = Path(path)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
        return restore_durable_state(payload, workspace_root=workspace_root)
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as error:
        raise ValueError(f'恢复状态损坏：{path}: {error}') from error


@contextmanager
def _state_write_lock(path):
    from .workspace_access import require_writer
    require_writer(path)
    path = path.resolve()
    lock = path.with_suffix(path.suffix + '.lck')
    deadline = time.monotonic()
    try:
        state = path.parent.parent
        if path.parent.name == 'sessions' and state.parts[-2:] == ('.pyteck', 'state'):
            with acquire(workspace_lock(state.parent.parent), 'shared', deadline):
                with acquire(lock, 'exclusive', deadline):
                    yield
        else:
            with acquire(lock, 'exclusive', deadline):
                yield
    except WorkspaceLocked as error:
        raise WorkspaceLocked('另一视图正在写入恢复状态，请刷新后重试') from error


def save_durable_state(path, state, *, viewer_id=None, expected_revision=None):
    """Atomically persist durable state and increment its optimistic revision."""
    path = Path(path)
    with _state_write_lock(path):
        return _save_durable_state_locked(path, state, viewer_id=viewer_id,
                                         expected_revision=expected_revision)


def _save_durable_state_locked(path, state, *, viewer_id=None, expected_revision=None):
    current = None
    if path.is_file():
        try:
            current = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            raise ValueError(f'无法读取现有恢复状态：{path}')
    if current is not None and not isinstance(current, dict):
        raise ValueError(f'现有恢复状态不是对象：{path}')
    try:
        actual = int((current or {}).get('revision', 0))
    except (ValueError, TypeError) as error:
        raise ValueError('现有恢复状态版本号无效') from error
    if expected_revision is not None and actual != int(expected_revision):
        raise WorkspaceError('RevisionConflict', phase='session',
                             differences=[{'field': 'expected_revision',
                                           'expected': expected_revision, 'actual': actual}],
                             message=f'恢复状态已被其他视图更新（期望 {expected_revision}，实际 {actual}）')
    state = dict(state)
    state['state_revision'] = actual + 1
    envelope = durable_state(state, viewer_id=viewer_id, expected_revision=actual)
    path.parent.mkdir(parents=True, exist_ok=True)
    from .atomic_io import atomic_json
    atomic_json(path, envelope)
    return envelope


def semantic_signature(value):
    if isinstance(value, str):
        value = yaml.safe_load(value) or {}
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str,
                                    ensure_ascii=False).encode()).hexdigest()


def merge_inputs(config, datasets, mechanisms, output=None):
    result = deepcopy(config or {})
    defaults = {'schema_version': 1, 'solver': {'verify': True},
                'grid': {'enabled': False}, 'scoring': {}, 'figure': {},
                'workers': 0, 'dataset_configs': {}}
    for key, value in defaults.items():
        result.setdefault(key, value)
    result['datasets'] = list(dict.fromkeys(str(Path(p).resolve()) for p in datasets))
    old = {m['id']: m for m in result.get('mechanisms', [])}
    result['mechanisms'] = [{**deepcopy(old.get(m['id'], {})), **deepcopy(m)}
                            for m in mechanisms]
    if output is not None:
        result['output'] = str(output)
    return result


def precheck_signature(config, selected_ids=None, root=None, *,
                       _include_retired_verify=False, _hash_inputs=True):
    data = yaml.safe_load(config) if isinstance(config, str) else deepcopy(config)
    data = data or {}
    for key in ('output', 'workers', 'scoring', 'figure', 'reuse_results', 'retry_failed', 'task_timeout_seconds'):
        data.pop(key, None)
    # Explicit defaults and omitted defaults describe the same configuration.
    # Recreating controls on another page must not invalidate its check.
    from .models import DEFAULT_SOLVER, REACTOR_NET_DEFAULTS
    if isinstance(data.get('solver', {}), dict):
        data['solver'] = {**DEFAULT_SOLVER, **REACTOR_NET_DEFAULTS,
            'backend':'cantera', 'linear_solver':'dense', 'ignition_write_interval':0.0,
            **data.get('solver', {})}
        if not _include_retired_verify:
            data['solver'].pop('verify', None)
    if selected_ids is not None:
        data['mechanisms'] = [m for m in data.get('mechanisms', []) if m['id'] in selected_ids]
    if not _hash_inputs:
        return semantic_signature(data)
    base = Path(root or '.')
    paths = list(data.get('datasets', []))
    for m in data.get('mechanisms', []):
        paths.extend(m[k] for k in ('path', 'thermo', 'transport') if m.get(k))
    hashes = {}
    for value in paths:
        path = (base / Path(value)).resolve()
        try:
            hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            hashes[str(path)] = 'unavailable'
    return semantic_signature({'config': data, 'inputs': hashes})


def invalidate_precheck(state):
    from .ui_backend import invalidate_prepared
    invalidate_prepared(state)
    for key in ('confirmation_context', 'selection_prechecked', 'selection_confirmed'):
        state.pop(key, None)


def precheck_valid(state, *, root=None, selection_applied=True):
    from .ui_data_selection import dataset_selection_matches_config

    selected = state.get('run_mechanism_ids') or []
    base = root or state.get('workspace_root') or Path.cwd()
    try:
        config = yaml.safe_load(state.get('config_text', '')) or {}
        advanced = state.get('advanced_config_text')
        baseline = state.get('advanced_config_baseline')
        pending = (baseline is not None and advanced != baseline
                   and precheck_signature(advanced, selected, base)
                   != precheck_signature(baseline, selected, base))
        valid = bool(selection_applied and selected and config
            and not pending and not state.get('task_numeric_edit')
            and set(state.get('input_run_ids', selected)) == set(selected)
            and dataset_selection_matches_config(state, config, base)
            and isinstance(state.get('precheck_report'), dict)
            and state.get('checked_mechanisms') == selected
            and state.get('checked_signature') == precheck_signature(config, selected, base))
    except (AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError):
        valid = False
    if not valid:
        invalidate_precheck(state)
    return valid


def apply_config(state, config):
    try:
        previous = yaml.safe_load(state.get('config_text', '')) or {}
        before = precheck_signature(previous, state.get('run_mechanism_ids'),
                                    state.get('workspace_root'))
    except (AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError):
        previous, before = {}, None
    after = precheck_signature(config, state.get('run_mechanism_ids'), state.get('workspace_root'))
    state['config_text'] = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
    state['mechanism_entries'] = deepcopy(config.get('mechanisms', []))
    state['mechanism_list_yaml'] = yaml.safe_dump(config.get('mechanisms', []), allow_unicode=True)
    # Widgets may already have been rendered; these are applied on the next rerun.
    if 'selection_editing' not in state and ('input_datasets' not in state or
            previous.get('datasets', []) != config.get('datasets', [])):
        state['pending_input_datasets'] = list(config.get('datasets', []))
    if before != after:
        invalidate_precheck(state)


@lru_cache(maxsize=4096)
def _content_hash(path, stamp, size):
    identity = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            identity.update(chunk)
    return identity.hexdigest()


def _file_identity(path):
    path = Path(path)
    try:
        stat = path.stat()
        return [path.name, _content_hash(str(path), stat.st_mtime_ns, stat.st_size)]
    except OSError:
        return [path.name, None]


def component_signatures(state):
    result = {}
    if 'selection_editing' in state:
        from .selection_service import project_selection_state
        selection = project_selection_state(state)
        for scope in (selection['editing'], selection['applied']):
            if scope is not None:
                scope['config'].pop('output', None)
        from .ui_task_controls import pending_task_settings
        settings = pending_task_settings(state, selection['editing']['config'])
        if settings:
            selection['pending_settings'] = settings
        baseline = state.get('advanced_config_baseline')
        if baseline is not None and state.get('advanced_config_text', baseline) != baseline:
            selection['advanced_draft'] = state['advanced_config_text']
        result['config'] = semantic_signature(selection)
    elif state.get('config_text') or any(key in state for key in
                                         ('input_run_ids', 'run_mechanism_ids', 'input_datasets', 'input_extra')):
        try:
            config = yaml.safe_load(state.get('config_text', '')) or {}
            if isinstance(config, dict):
                config.pop('output', None)
            fields = {}
        except yaml.YAMLError:
            config, fields = {}, {'invalid_draft': state['config_text']}
        if isinstance(config, dict):
            from .selection_service import ExperimentSelection
            root = state.get('data_root') or state.get('workspace_root') or Path.cwd()
            if 'input_datasets' in state or state.get('input_extra'):
                selection = ExperimentSelection.from_sources(
                    state.get('input_datasets', []), state.get('input_extra', ''), root)
                fields.update(table=sorted(selection.table), manual=sorted(selection.manual))
            for key in ('input_run_ids', 'run_mechanism_ids'):
                if key in state:
                    fields[key] = sorted(state[key] or [])
        result['config'] = semantic_signature({'config': config, **fields} if fields else config)
    loaded = state.get('loaded_run')
    if loaded:
        manifest = loaded[0]
        result['simulation'] = semantic_signature({
            'run_id': manifest.get('run_id'),
            'created': manifest.get('created_utc'), 'finished': manifest.get('finished_utc'),
            'status': manifest.get('status'), 'snapshot': manifest.get('snapshot'),
            'case_ids': sorted((c.get('case_id', c.get('id')) for c in manifest.get('cases', [])), key=str),
            'results': sorted([{key: value for key, value in row.items()
                         if key not in {'history_path', 'log_path'}}
                        for row in manifest.get('results', [])], key=semantic_signature)})
        result['scoring'] = semantic_signature({'source': result['simulation'],
                                               'settings': state.get('score_text', '')})
    work = state.get('loaded_work_output')
    if work:
        files = sorted((Path(work) / 'figures').glob('*'))
        if files:
            result['figures'] = semantic_signature([_file_identity(p) for p in files if p.is_file()])
    directories = state.get('analysis_directories', []) or ([state['analysis_directory']]
                    if state.get('analysis_directory') else [])
    if directories:
        result['analysis'] = semantic_signature(sorted(
            [_file_identity(Path(p)/'report.json') for p in directories], key=semantic_signature))
    return result


def dirty_components(state):
    saved = state.get('saved_component_signatures', {})
    return [k for k, v in component_signatures(state).items() if saved.get(k) != v]


def mark_saved(state, components):
    saved = dict(state.get('saved_component_signatures', {}))
    current = component_signatures(state)
    for key in components:
        if key in current:
            saved[key] = current[key]
    state['saved_component_signatures'] = saved




def reset_draft(state):
    prefixes = ('input_', 'mechanism_', 'mechanisms_', 'analysis_', 'figure_',
                'grid_', 'ignition_', 'backend_', 'check_backend_', 'data_backend_', 'run_',
                'advanced_config_', 'dataset_', 'task_', 'selection_')
    exact = {'config_text', 'confirmed', 'confirmation_context', 'checked_signature', 'checked_text',
             'checked_mechanisms', 'score_text', 'saved_component_signatures',
             'pending_mechanisms', 'pending_input_datasets', 'launched_selection',
             'force_rerun', 'retry_failed', 'precheck_report', 'prepared_cases',
             'prepared_count', 'completion', 'error', 'progress', 'action_notice',
             'result_load_notice', 'pending_saved_result_output', 'saved_result_output',
             'loaded_source_output', 'requested_navigation', 'rerun_confirmation',
             'pending_edit_page', 'pending_task_settings', 'data_scope_error'}
    for key in list(state):
        if key in exact or key.startswith(prefixes):
            state.pop(key, None)


