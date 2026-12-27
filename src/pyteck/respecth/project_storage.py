"""Unsaved session workspaces and explicit, self-contained project snapshots."""
from datetime import datetime,timezone
from pathlib import Path
import json
import re
import uuid
from .atomic_io import atomic_json
from .cache_maintenance import contained,files_under


def new_session(root):
    # Work in progress is temporary; only published projects are retained.
    directory=Path(root).resolve()/'sessions'/uuid.uuid4().hex
    directory.mkdir(parents=True)
    atomic_json(directory/'session.json',{'schema_version':1,'temporary':True,'project_id':directory.name,
        'created_utc':datetime.now(timezone.utc).isoformat(),'components':[]})
    return directory


def session_project_id(workspace, project_id=None):
    """Keep one project identity through computation, publication and reload."""
    marker = Path(workspace) / 'session.json'
    data = json.loads(marker.read_text(encoding='utf-8'))
    fallback = Path(workspace).name
    if not re.fullmatch(r'[0-9a-f]{32}', fallback):
        fallback = uuid.uuid5(uuid.NAMESPACE_URL, str(Path(workspace).resolve())).hex
    identity = project_id or data.get('project_id') or fallback
    if not re.fullmatch(r'[0-9a-f]{32}', str(identity)):
        raise ValueError('项目身份必须是32位UUID十六进制串')
    if data.get('project_id') != identity:
        data['project_id'] = identity
        atomic_json(marker, data)
    return identity


def result_ownership(directory):
    """Resolve result ownership from its registered session directory."""
    directory = Path(directory).resolve()
    for session in (directory, *directory.parents):
        if (session / 'session.json').is_file():
            return {'project_id': session_project_id(session), 'session_id': session.name}
    return {}


def record_component(workspace,directory):
    workspace=Path(workspace);path=workspace/'session.json'
    data=json.loads(path.read_text(encoding='utf-8'))
    value=str(Path(directory).resolve())
    if value not in data['components']:
        data['components'].append(value);atomic_json(path,data)


def temporary_session_headers(root):
    """Read only session/project markers for the startup chooser."""
    root = Path(root).resolve()
    rows = []
    for marker in (root/'sessions').glob('*/session.json'):
        try:
            contained(root, marker)
            data = json.loads(marker.read_text(encoding='utf-8'))
            if not data.get('temporary'):
                continue
            name = '未保存会话'
            identity = str(data.get('project_id', ''))
            if re.fullmatch(r'[0-9a-f]{32}', identity):
                project_marker = root/'projects'/identity/'project.json'
                if project_marker.is_file():
                    contained(root, project_marker)
                    project = json.loads(project_marker.read_text(encoding='utf-8'))
                    if isinstance(project.get('name'), str):
                        name = project['name']
            rows.append({'directory':str(marker.parent), 'created':data['created_utc'],
                         'name':name, 'project_id':identity})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(rows, key=lambda row:row['created'], reverse=True)


def temporary_sessions(root, *, selected=None):
    root=Path(root).resolve();output=[]
    if selected is None:
        session_files=list((root/'sessions').glob('*/session.json'))
    else:
        directories = [Path(value).resolve() for value in selected]
        session_files = [directory/'session.json' for directory in directories if directory.parent == root/'sessions']
    for path in session_files:
        try:
            data=json.loads(path.read_text(encoding='utf-8'))
            if not data.get('temporary'): continue
            components=[path.parent]
            allowed=[root/name for name in ('analysis','analysis-batches','analysis-comparisons')]
            allowed += [root/'results'/name for name in ('analysis','analysis-batches','analysis-comparisons')]
            for value in data.get('components',[]):
                directory=contained(root,Path(value))
                if directory.is_relative_to(path.parent):
                    # Already covered by the session root; never double-count
                    # files or attempt to remove a child after its parent.
                    continue
                if directory.parent in allowed and directory.name.startswith('temporary-'+path.parent.name+'-'):
                    components.append(directory)
                else: raise ValueError('Unexpected temporary component')
            # Older interrupted jobs could publish their report before adding
            # the component to session.json. Recover that exact session scope.
            for parent in allowed:
                for directory in parent.glob('temporary-'+path.parent.name+'-*'):
                    contained(root, directory)
                    if directory.is_dir() and any((directory / name).is_file()
                            for name in ('report.json', 'job.json', 'jobs.json')):
                        components.append(directory)
            components=list(dict.fromkeys(components))
            size=sum(p.stat().st_size for d in components for p in files_under(d))
            output.append({'directory':str(path.parent),'created':data['created_utc'],'bytes':size,
                           'components':list(map(str,components))})
        except (OSError,ValueError,KeyError): continue
    return output




def analysis_destination(root,state,kind,identity):
    workspace=state.get('session_workspace')
    if workspace:
        session_project_id(workspace, state.get('active_project_id'))
        directory=Path(workspace)/kind/identity
        record_component(workspace,directory)
        return directory
    # CLI and legacy callers without a session retain the historical location.
    legacy=Path(root)/'results'/kind
    return legacy/identity


def writable_analysis_directory(root, directory, kind='analysis'):
    """Validate an analysis output, accepting legacy and registered sessions.

    Project revisions and materialized result views are never job outputs.
    """
    root=Path(root).resolve();directory=Path(directory).resolve()
    contained(root,directory)
    legacy=root/'results'/kind
    if directory.is_relative_to(legacy): return directory
    for base in (root/'sessions',):
        if directory.is_relative_to(base):
            relative=directory.relative_to(base)
            if (len(relative.parts)>=3 and relative.parts[1]==kind
                    and (base/relative.parts[0]/'session.json').is_file()):
                return directory
    raise ValueError(f'Analysis output must stay inside a registered session/{kind} or results/{kind}')
