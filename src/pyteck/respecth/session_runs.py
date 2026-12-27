"""Choose a session run without overwriting a different frozen task."""
import json
from pathlib import Path
import uuid

from .ui_state import precheck_signature


def reuse_directories(values, root):
    """Normalize explicitly requested reuse paths in the same way everywhere."""
    if isinstance(values, str):
        values = values.splitlines()
    paths = []
    for value in values or ():
        text = str(value).strip().strip('"')
        if not text:
            continue
        path = Path(text).expanduser()
        paths.append(str((Path(root) / path).resolve()))
    return list(dict.fromkeys(paths))


def plan_session_run(config, state, root, *, force_new=False):
    from .run_ownership import run_owner
    session = Path(state['session_workspace']).resolve()
    from .workspace_access import managed_root
    if managed_root(root) is None and (session / 'session.json').is_file():
        from .project_storage import session_project_id
        session_project_id(session, state.get('active_project_id'))
    signature = precheck_signature(config, root=root)
    requested = reuse_directories(config.get('reuse_results', []), root)
    automatic = []
    planned = state.get('planned_session_run', {})
    output = Path(state.get('output') or session / 'runs/main').resolve()
    if not output.is_relative_to(session):
        if run_owner(output)['active']:
            raise ValueError('旧后台任务仍在运行，请完成或取消后再开始新的会话运行。')
        output = session / 'runs/main'
    marker = output / 'manifest.json'
    if marker.is_file():
        previous = json.loads(marker.read_text(encoding='utf-8'))
        changed = precheck_signature(previous.get('config', {}), root=root) != precheck_signature(config, root=root)
        if force_new or changed:
            if run_owner(output)['active']:
                raise ValueError('当前运行尚未结束，不能替换其冻结配置。')
            source = str(output)
            if (not force_new and planned.get('signature') == signature
                    and planned.get('source') == source
                    and Path(planned.get('output', session)).resolve().is_relative_to(session)):
                output = Path(planned['output'])
            else:
                output = session / 'runs' / uuid.uuid4().hex
                state['planned_session_run'] = {'signature': signature, 'output': str(output),
                                                'source': source, 'reuse_results': [source]}
            automatic.append(source)
    elif (planned.get('signature') == signature and planned.get('output')
          and Path(planned['output']).resolve() == output):
        # After launch updates state.output to the chosen (still empty) run,
        # retain the automatic sources discovered during precheck/preview.
        automatic.extend(planned.get('reuse_results', []))
    # A changed numerical setup may create several runs. Keep all this
    # session's result sources discoverable, including loaded project views.
    owned = [str(p.parent) for p in (session / 'runs').glob('*/manifest.json')]
    owned.extend((state.get('project_working_set') or {}).get('runs', []))
    if state.get('loaded_output'):
        owned.append(state['loaded_output'])
    automatic.extend(p for p in owned if Path(p).resolve().is_relative_to(session)
                     and (Path(p) / 'manifest.json').is_file()
                     and Path(p).resolve() != output)
    config['reuse_results'] = reuse_directories(requested + automatic, root)
    config['output'] = str(output)
    return config
