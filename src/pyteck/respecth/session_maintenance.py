"""Permanent cleanup of idle sessions with ownership and dependency checks."""
from pathlib import Path
import hashlib
import json
import os

from .cache_maintenance import contained, files_under
from .run_ownership import run_owner


def _top_targets(paths):
    paths = sorted({Path(p).resolve() for p in paths}, key=lambda p: len(p.parts))
    return [p for p in paths if not any(p != q and p.is_relative_to(q) for q in paths)]


def _checked_tree(root, directory):
    contained(root, directory)
    def scan_error(error):
        raise OSError(f'无法完整检查会话目录：{error}') from error
    for folder, dirs, files in os.walk(directory, followlinks=False, onerror=scan_error):
        for name in dirs + files:
            contained(root, Path(folder) / name)


def _fingerprint(paths):
    result = hashlib.sha256()
    for directory in paths:
        for path in sorted(files_under(directory)):
            stat = path.stat()
            result.update(f'{path}:{stat.st_size}:{stat.st_mtime_ns}'.encode())
    return result.hexdigest()


def _references(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == 'provenance' and isinstance(item, dict):
                yield from _references(item.get('backend_inputs', {}))
                continue
            if key in {'runs', 'analyses', 'comparisons'} and isinstance(item, list):
                yield from (value for value in item if isinstance(value, str))
            if key in {'history_path', 'all_species_path', 'path', 'directory',
                       'source_path', 'source_directory'} and isinstance(item, str) and item:
                yield item
            yield from _references(item)
    elif isinstance(value, list):
        for item in value:
            yield from _references(item)


def reference_users(root, targets):
    """Find numerical dependencies; provenance-only sources are not dependencies."""
    root = Path(root).resolve()
    targets = _top_targets(targets)
    users = []
    manifest_parents = {}
    resolved_references = {}
    selected_ids = {target.name for target in targets if (target / 'session.json').is_file()}
    for base in ('results', 'sessions', '.cache/sessions', 'projects', 'analysis', '.pyteck/state/sessions'):
        for path in files_under(root / base):
            if path.suffix != '.json' or any(path.is_relative_to(t) for t in targets):
                continue
            # The run manifest contains the resolved dependencies of its
            # per-case cache and prepared mechanism records. Reading those
            # thousands of duplicate records makes routine cleanup stall.
            if path.parent.name in {'cache', 'prepared'}:
                owner = path.parent.parent
                if owner not in manifest_parents:
                    manifest_parents[owner] = (owner / 'manifest.json').is_file()
                if manifest_parents[owner]:
                    continue
            if base == '.pyteck/state/sessions' and path.stem in selected_ids:
                continue
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                # Corrupt metadata can hide references; fail closed for files
                # that normally describe numerical objects.
                if path.name in {'manifest.json', 'job.json', 'report.json', 'revision.json'}:
                    users.append({'path': str(path), 'reason': '元数据无法读取，不能证明依赖安全'})
                continue
            for ref in _references(data):
                candidate = Path(ref)
                if not candidate.is_absolute():
                    candidate = path.parent / candidate
                if candidate not in resolved_references:
                    resolved_references[candidate] = candidate.resolve()
                resolved = resolved_references[candidate]
                if any(resolved.is_relative_to(t) for t in targets):
                    users.append({'path': str(path), 'reason': '仍引用所选会话的文件'})
                    break
    return users


def _active_analysis_users(targets):
    import psutil
    users = []
    for process in psutil.process_iter(['pid', 'cmdline', 'cwd']):
        try:
            args = process.info.get('cmdline') or []
            if not any(arg in {'pyteck.respecth.analysis_job', 'pyteck.respecth.analysis_batch_job'} for arg in args):
                continue
            cwd = Path(process.info.get('cwd') or '.')
            for arg in args:
                candidate = Path(arg)
                if not candidate.is_absolute(): candidate = cwd / candidate
                if any(candidate.resolve().is_relative_to(target) for target in targets):
                    users.append({'path': str(candidate), 'reason': f'工况分析运行中（PID {process.pid}）'})
                    break
        except (psutil.Error, OSError, ValueError):
            continue
    return users


def session_preview(root, selected, *, view_id=None):
    """Return deletion scope without changing any file or UI state."""
    from .project_storage import temporary_sessions
    root = Path(root).resolve()
    selected = set(map(str, selected))
    sessions = temporary_sessions(root, selected=selected)
    found = {s['directory'] for s in sessions}
    targets = _top_targets(c for s in sessions for c in s['components'])
    reasons = [{'path': value, 'reason': '会话不存在或不属于当前工作区'}
               for value in selected - found]
    for target in targets:
        _checked_tree(root, target)
        for lock in target.rglob('run.lock'):
            if run_owner(lock.parent)['active']:
                reasons.append({'path': str(lock.parent), 'reason': '计算仍在运行'})
    reasons.extend(reference_users(root, targets))
    reasons.extend(_active_analysis_users(targets))
    # A session may be viewed from another browser tab.  The state coordinator
    # owns the lease format; fail closed when an unrelated active lease exists.
    try:
        from .ui_state import active_session_writer
        for session in sessions:
            reason = active_session_writer(root, session['directory'], view_id=view_id)
            if reason:
                reasons.append({'path': session['directory'], 'reason': reason})
    except ImportError:
        pass
    return {'schema_version': 1, 'sessions': sessions, 'targets': list(map(str, targets)),
            'bytes': sum(p.stat().st_size for d in targets for p in files_under(d)),
            'fingerprint': _fingerprint(targets), 'blocked': reasons,
            'session_fingerprints': {session['directory']: _fingerprint(
                _top_targets(session['components'])) for session in sessions}}


def delete_sessions(root, selected, *, state=None, confirmed=False, preview=None):
    """Permanently remove explicitly selected unsaved sessions.

    Each selection is revalidated immediately before deletion. Busy, referenced,
    leased, changed, or unsafe sessions are returned in ``skipped`` and do
    not prevent independent idle selections from being removed.
    """
    from .workspace_access import require_writer
    require_writer(root)
    if not confirmed:
        raise ValueError('永久删除未保存会话须明确确认')
    root = Path(root).resolve()
    selected = list(dict.fromkeys(str(Path(value).resolve()) for value in selected))
    result = {'deleted': [], 'skipped': [], 'errors': []}
    expected = preview.get('session_fingerprints', {}) if preview is not None else None
    for value in selected:
        try:
            current = session_preview(root, [value],
                                      view_id=state.get('viewer_id') if state is not None else None)
            if current['blocked']:
                result['skipped'].append({'path': value, 'reason': '；'.join(
                    reason['reason'] for reason in current['blocked']), 'details': current['blocked']})
                continue
            if expected is not None and expected.get(value) != current['session_fingerprints'].get(value):
                result['skipped'].append({'path': value, 'reason': '预览后内容已变化，请重新预览'})
                continue
            targets = [Path(item) for item in current['targets']]
            if state is not None:
                def selected_path(item):
                    return isinstance(item, (str, Path)) and bool(item) and any(
                        Path(item).resolve().is_relative_to(target) for target in targets)
                current_selected = selected_path(state.get('session_workspace'))
                worker, analysis = state.get('worker'), state.get('analysis_process')
                view_selected = current_selected or any(selected_path(state.get(key)) for key in
                    ('output', 'loaded_output', 'loaded_work_output', 'analysis_directory'))
                view_selected = view_selected or any(selected_path(item)
                    for item in state.get('analysis_directories', []))
                if view_selected and ((worker and worker.is_alive()) or
                                      (analysis and analysis.poll() is None)):
                    result['skipped'].append({'path': value, 'reason': '当前任务仍在运行'})
                    continue
                if not current_selected and any(selected_path(reference) for reference in
                        _references(state.get('project_working_set', {}))):
                    result['skipped'].append({'path': value, 'reason': '当前项目工作集合仍引用该会话'})
                    continue
            for target in targets:
                contained(root, target)
                if target.exists():
                    from .project_repository import _rmtree
                    _rmtree(target)
            metadata = root / '.pyteck/state/sessions' / (Path(value).name + '.json')
            contained(root, metadata)
            result['deleted'].append(value)
            try:
                metadata.unlink(missing_ok=True)
            except OSError as error:
                result['errors'].append({'path': str(metadata), 'reason': f'会话已删除，恢复记录清理失败 {error}'})
            if state is not None and view_selected:
                from .cache_maintenance import release_views
                release_views(state)
                for key in ('loaded_source_output', 'completion', 'error', 'progress',
                            'saved_result_output', 'pending_saved_result_output',
                            'events', 'worker', 'analysis_process', 'run_controls_active'):
                    state.pop(key, None)
            if state is not None and current_selected:
                from .project_storage import new_session
                from .ui_state import reset_draft, persist_session_state
                reset_draft(state)
                for key in ('active_project_directory', 'active_project_id', 'active_project_name',
                            'active_project_revision_id', 'project_working_set',
                            'viewed_project_directory', 'viewed_revision_id',
                            'saved_component_signatures', 'state_persistence_session',
                            'ui_persistence_signature', 'state_revision', 'latest_project_run', 'auto_load_run_output'):
                    state.pop(key, None)
                workspace = new_session(root)
                state.update(session_workspace=str(workspace), output=str(workspace / 'runs/main'),
                             project_working_set={'runs': [], 'analyses': [], 'comparisons': []})
                try:
                    persist_session_state(root, state, expected_revision=0)
                except (OSError, ValueError) as error:
                    state['state_persistence_error'] = str(error)
        except (OSError, ValueError, KeyError, TypeError) as error:
            result['errors'].append({'path': value, 'reason': str(error)})
    return result

