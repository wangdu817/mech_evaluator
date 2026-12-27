"""Project-owned results and disposal of idle temporary workspaces."""
from pathlib import Path


def cleanup_idle_sessions(root, *, current_session=None, viewer_id=None, selected=None):
    """Delete registered temporary sessions, retaining live or referenced work."""
    from .project_storage import temporary_sessions
    from .session_maintenance import delete_sessions
    current = Path(current_session).resolve() if current_session else None
    candidates = selected if selected is not None else [
        row['directory'] for row in temporary_sessions(root)]
    candidates = [str(Path(value).resolve()) for value in candidates
                  if Path(value).resolve() != current]
    report = {'deleted': [], 'skipped': [], 'errors': []}
    # An idle session may reference another idle session's frozen view. Once
    # its owner is removed, retry the dependency instead of leaving it until
    # the next application start. Live users are checked on every pass.
    while candidates:
        batch = delete_sessions(root, candidates, state={'viewer_id': viewer_id}, confirmed=True)
        report['deleted'].extend(batch['deleted'])
        report['errors'].extend(batch['errors'])
        report['skipped'] = batch['skipped']
        if not batch['deleted']:
            break
        candidates = [item['path'] for item in batch['skipped']]
    return report


def clear_current_project(root, state):
    """End the current project, preserving published revisions only."""
    from .session_maintenance import delete_sessions
    session = state.get('session_workspace')
    if not session:
        return
    report = delete_sessions(root, [session], state=state, confirmed=True)
    if report['skipped'] or report['errors']:
        raise ValueError('；'.join(item['reason'] for item in report['skipped'] + report['errors']))
    for key in ('project_save_ready', 'project_save_portable', 'project_missing_inputs', 'project_cleanup_pending'):
        state.pop(key, None)
    state['project_save_name'] = ''
    state['project_notice'] = '已清除临时数据，已保存项目保留。'
    from .cache_maintenance import cleanup
    try:
        cache = cleanup(root, categories=('obsolete', 'previews', 'archives'))
        report['cache'] = cache
        report['errors'].extend({'reason': error} for error in cache['errors'])
    except (OSError, ValueError) as error:
        report['errors'].append({'reason': str(error)})
    state['project_cleanup_report'] = report
    return report
