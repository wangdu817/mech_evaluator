"""Atomic, portable project revisions for the current save/load workflow."""
from __future__ import annotations

from datetime import datetime, timezone
from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
import json
import hashlib
import logging
import os
import re
import shutil
import tempfile
import threading
import unicodedata
import time
import uuid

from . import project_v3 as v3
from .workspace_locks import acquire, project_lock, workspace_lock
from .workspace_protocol import WorkspaceError, WorkspaceLocked


SCHEMA_VERSION = 3
_BINDINGS = {'_cache_backend', '_cache_engine', '_cache_xml', '_cache_software',
             'history_receipt', 'cache_identity'}
PORTABLE_PREFIX = "@revision"
_LOG = logging.getLogger(__name__)
_REPOSITORY_GUARD = threading.Lock()
_REPOSITORY_LOCKS = {}
_READ_PINS = Counter()
_LOCAL_PINS = threading.local()
_CATALOG_WRITE = threading.local()
_REVISION_ID = re.compile(r"r\d{6}")
_NAME_RE = re.compile(r"[\w\-\u4e00-\u9fff ]{1,80}")


def _publish_directory(source, destination):
    """Retry transient Windows sharing locks during revision publication."""
    for attempt in range(8):
        try:
            _durable_move(source, destination)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(min(.05 * 2 ** attempt, .5))


def _root(root) -> Path:
    return Path(root).resolve()


def _projects(root) -> Path:
    return _root(root) / "projects"


def _safe_name(name: str) -> str:
    value = unicodedata.normalize("NFKC", str(name or "")).strip()
    if not value or not _NAME_RE.fullmatch(value) or value in {".", ".."}:
        raise ValueError("项目名仅允许中文、字母、数字、空格、下划线和短横线，最多 80 字")
    return value


def _project_dir(root, project) -> Path:
    path = Path(project)
    if not path.is_absolute():
        path = _projects(root) / path
    path = path.resolve()
    if not path.is_relative_to(_projects(root).resolve()):
        raise ValueError("项目目录必须位于工作区 projects 内")
    from .cache_maintenance import contained
    contained(_projects(root), path)
    if not (path / "project.json").is_file():
        raise ValueError(f"不是有效项目：{path}")
    return path


def _copy_tree(source: Path, target: Path, *, preserve=False):
    from .cache_maintenance import contained, files_under
    _reject_reparse(source)
    source = source.resolve()
    if not source.is_dir():
        raise ValueError(f"找不到成果目录：{source}")
    target.mkdir(parents=True, exist_ok=True)
    _reject_links(source)
    for item in files_under(source):
        contained(source, item)
        relative = item.relative_to(source)
        if not preserve and any(part in {'.previews', 'saved-batches', 'rerun-backups', 'recovery-backups'} for part in relative.parts):
            continue
        if not preserve and (item.name in {'run.lock', 'CANCEL'} or item.suffix in {'.tmp', '.zip'}):
            continue
        output = target / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        _copy_file(item, output)


def _reject_links(directory):
    _reject_reparse(directory)
    for folder, dirs, names in os.walk(directory, followlinks=False):
        for name in dirs + names:
            candidate = Path(folder) / name
            _reject_reparse(candidate)


def _file_record(path):
    with _extended(path).open('rb') as stream:
        return os.fstat(stream.fileno()).st_size, hashlib.file_digest(stream, 'sha256').hexdigest()


def _copy_file(source, target):
    """Copy and verify the source bytes before allowing their publication."""
    _reject_reparse(source)
    expected = _file_record(source)
    shutil.copyfile(_extended(source), _extended(target))
    if _file_record(target) != expected:
        raise ValueError(f'复制后的文件长度或 SHA-256 校验失败：{target}')
    _sync_file(target)


def _sync_file(path):
    with _extended(path).open('r+b') as stream:
        os.fsync(stream.fileno())


def _extended(path):
    value = str(Path(path).resolve())
    if os.name == 'nt' and not value.startswith('\\\\?\\'):
        return Path('\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value)
    return Path(value)


def _rmtree(path, **kwargs):
    """Remove a repository-owned tree through the extended Win32 path."""
    return shutil.rmtree(_extended(path), **kwargs)


def _unlink(path, **kwargs):
    return _extended(path).unlink(**kwargs)


def _rewrite_paths(value, mapping, cache=None):
    if cache is None:
        cache = {}
    if isinstance(value, dict):
        # Scientific mechanism identities include the original provenance input
        # records. Preserve their exact path text; materialized mechanism.path
        # resolves the archived bytes when those source paths are unavailable.
        rewritten = {}
        for key, item in value.items():
            if key in _BINDINGS:
                rewritten[key] = item
            elif key == 'provenance':
                provenance = dict(item)
                if 'backend_inputs' in provenance:
                    provenance['backend_inputs'] = _rewrite_paths(provenance['backend_inputs'], mapping, cache)
                rewritten[key] = provenance
            elif key == 'dataset_configs':
                rewritten[key] = {_rewrite_paths(k, mapping, cache): _rewrite_paths(v, mapping, cache)
                                  for k, v in item.items()}
            else:
                rewritten[key] = _rewrite_paths(item, mapping, cache)
        return rewritten
    if isinstance(value, list):
        return [_rewrite_paths(item, mapping, cache) for item in value]
    if isinstance(value, str):
        if value in cache:
            return cache[value]
        for source, target in mapping:
            if value == source or value.startswith(source + "\\") or value.startswith(source + "/"):
                suffix = value[len(source):]
                if target.startswith(PORTABLE_PREFIX):
                    suffix = suffix.replace('\\', '/')
                cache[value] = target + suffix
                return cache[value]
        cache[value] = value
    return value


def _rewrite_files(directory: Path, mapping, *, paths=None):
    cache = {}
    for path in _metadata_files(directory) if paths is None else paths:
        if not _extended(path).is_file() or (path.suffix.lower() != '.json' and path.name not in
                {'draft.yaml', 'config.yaml', 'precheck-config.yaml', 'figure.yaml', 'scoring.yaml'}):
            continue
        try:
            if path.suffix.lower() == ".json":
                data = json.loads(_extended(path).read_text(encoding="utf-8"))
                path.parent.mkdir(parents=True, exist_ok=True)
                _write_json_portable(path, _rewrite_paths(data, mapping, cache))
            else:
                import yaml
                data = _read_metadata(path)
                _extended(path).write_text(yaml.safe_dump(_rewrite_paths(data, mapping, cache), allow_unicode=True,
                                               sort_keys=False), encoding="utf-8")
                _sync_file(path)
        except (OSError, ValueError, TypeError) as error:
            raise ValueError(f"成果元数据无法读取：{path}") from error


def _write_json_portable(path, data):
    """Flush an exclusive same-volume temporary file before atomically replacing JSON."""
    payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
    directory = _extended(path.parent)
    fd, temp = tempfile.mkstemp(prefix='.json-', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(8):
            try:
                _durable_move(temp, path, replace=True)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(min(.05 * 2**attempt, .5))
    finally:
        Path(temp).unlink(missing_ok=True)


atomic_json = _write_json_portable


_PATH_KEYS = {'history_path', 'all_species_path', 'thermo', 'transport', 'chem', 'therm', 'tran',
              'chemfile', 'thermfile', 'tranfile', 'summaryfile', 'conversion_log',
              'log_path', 'summary_path'}


def _dependencies(value):
    """Enumerate named inputs only, never installation directories or libraries."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _BINDINGS:
                continue
            if key == 'provenance':
                if isinstance(item, dict):
                    yield from _dependencies(item.get('backend_inputs', {}))
                continue
            if key in _PATH_KEYS and isinstance(item, str) and item:
                yield item, key not in {'summaryfile', 'conversion_log', 'log_path', 'summary_path'}
            elif key == 'path' and isinstance(item, str) and item and (
                    'sha256' in value or 'id' in value or 'phase' in value):
                yield item, True
            elif key == 'datasets' and isinstance(item, list):
                yield from ((p, True) for p in item if isinstance(p, str) and p)
            yield from _dependencies(item)
    elif isinstance(value, list):
        for item in value:
            yield from _dependencies(item)


def _metadata_files(directory):
    return (path for path in directory.rglob('*') if _extended(path).is_file()
            and path.name != v3.STATE_FILE and (path.suffix.lower() == '.json' or path.name in
                 {'draft.yaml', 'config.yaml', 'precheck-config.yaml', 'figure.yaml', 'scoring.yaml'}))


def _read_metadata(path):
    if path.suffix.lower() == '.json':
        return json.loads(_extended(path).read_text(encoding='utf-8'))
    import yaml
    return yaml.safe_load(_extended(path).read_text(encoding='utf-8'))


def _portable_file(staging, reference):
    relative = Path(reference.removeprefix(PORTABLE_PREFIX + '/'))
    if relative.is_absolute() or relative.drive or '..' in relative.parts:
        raise ValueError(f'修订路径越界：{reference}')
    target = staging / relative
    if not target.resolve().is_relative_to(staging.resolve()):
        raise ValueError(f'修订路径越界：{reference}')
    return target


def _frozen_inputs(staging, path):
    """Resolve historical dataset references to the XML actually used by the run."""
    if path.name != 'manifest.json' or path.parent.parent != staging / 'runs':
        return {}
    result = {}
    for item in _read_metadata(path).get('experiments', []):
        target = path.parent / 'inputs' / f"{item.get('id')}.xml"
        if item.get('path') and target.resolve().is_relative_to(path.parent / 'inputs') and _extended(target).is_file():
            result[item['path']] = target
    return result


def _bundle_dependencies(staging, mapping, *, paths=None, draft=False):
    """Close required input/result references and report unresolved draft inputs."""
    from .models import file_hash

    archived = {}
    missing = set()
    paths = list(_metadata_files(staging) if paths is None else paths)
    frozen = {path.parent: _frozen_inputs(staging, path) for path in paths if path.name == 'manifest.json'}
    resolved = {}
    for path in paths:
        frozen_inputs = frozen.get(path.parent, {})
        for reference, required in _dependencies(_read_metadata(path)):
            if reference.startswith(PORTABLE_PREFIX + '/'):
                if not _extended(_portable_file(staging, reference)).is_file():
                    raise ValueError(f'结果依赖缺失：{reference}')
                continue
            mapped = _rewrite_paths(reference, mapping)
            if mapped.startswith(PORTABLE_PREFIX + '/') and _extended(_portable_file(staging, mapped)).is_file():
                continue
            source = Path(reference)
            if reference in frozen_inputs:
                source = frozen_inputs[reference]
            if not source.is_absolute() or not _extended(source).is_file():
                if required:
                    if draft and path == staging / 'draft.yaml':
                        missing.add(reference)
                    else:
                        raise ValueError(f'结果依赖缺失或未解析：{reference}')
                continue
            if source not in resolved:
                identity = file_hash(_extended(source))
                target = staging / 'dependencies' / (identity[:24] + source.suffix)
                if source.suffix.lower() == '.xml':
                    target = staging / 'dependencies' / identity[:24] / source.name
                target.parent.mkdir(parents=True, exist_ok=True)
                if target in archived:
                    if archived[target] != identity:
                        raise ValueError('依赖文件名哈希冲突，保存已中止')
                elif _extended(target).is_file():
                    if file_hash(_extended(target)) != identity:
                        raise ValueError('依赖文件名哈希冲突，保存已中止')
                else:
                    _copy_file(source, target)
                    if _file_record(target)[1] != identity:
                        raise ValueError(f'依赖文件在归档期间改变：{source}')
                archived[target] = identity
                resolved[source] = PORTABLE_PREFIX + '/' + target.relative_to(staging).as_posix()
            mapping.append((reference, resolved[source]))
    mapping[:] = sorted(dict.fromkeys(mapping), key=lambda pair: -len(pair[0]))
    return sorted(missing)


def _inventory(directory):
    return {path.relative_to(directory).as_posix(): _file_record(path)
            for path in sorted(directory.rglob('*')) if _extended(path).is_file()
            and path != directory / 'revision.json'}


def _fingerprint(directory):
    return {name: record[1] for name, record in _inventory(directory).items()}


def _notify_index(root):
    path = Path(root) / '.pyteck/state/catalog-generation.json'
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, {'generation': uuid.uuid4().hex})
    except OSError as error:
        _LOG.warning('项目已发布，目录索引刷新失败：%s', error)


def _logical_revision(meta):
    return meta.get('logical_revision', meta.get('latest_revision'))


def _check_revision(meta, expected):
    from .workspace_access import owned_root
    if (expected is not None or owned_root() is not None) and expected != _logical_revision(meta):
        raise WorkspaceError('RevisionConflict', phase='repository',
                             differences=[{'field': 'expected_revision', 'expected': expected,
                                           'actual': _logical_revision(meta)}],
                             message='项目已被其他视图更新，请重新载入后保存或另存为')


def _next_revision_id(project, logical=None):
    existing = [int(p.name[1:]) for p in (project / 'revisions').glob('r*')
                if _REVISION_ID.fullmatch(p.name)]
    if logical:
        existing.append(int(logical[1:]))
    return f'r{max(existing, default=0) + 1:06d}'


def _repository_guard(root):
    key = os.path.normcase(str(_root(root)))
    with _REPOSITORY_GUARD:
        return _REPOSITORY_LOCKS.setdefault(key, threading.RLock())


def _catalog_directory(root):
    return _root(root) / '.pyteck/state/project-locks/repository'


@contextmanager
def _repository_write(root, *, project=None, new_id=None):
    root = _root(root)
    from .workspace_identity import _local_path, _no_reparse_ancestors, _sync_path

    # Transitional local saves use the same volume admission as L2.
    ancestor = next(path for path in (root, *root.parents) if path.exists())
    _no_reparse_ancestors(ancestor)
    _local_path(ancestor)
    if _sync_path(root):
        raise ValueError('Synchronization directories only support read and archive operations')
    # Transition callers participate in L2 admission but continue using their
    # existing project format. The catalog also serializes all pointer writes.
    from .workspace_access import legacy_write_guard
    with legacy_write_guard(root), _project_lock(_catalog_directory(root)):
        previous = getattr(_CATALOG_WRITE, 'root', None)
        _CATALOG_WRITE.root = root
        try:
            actual = _project_dir(root, project).name if project else new_id
            # Older portable repositories may use non-UUID directory names.
            # They stay serialized by the catalog guard.
            guard = (acquire(project_lock(root, actual), 'exclusive', time.monotonic())
                     if actual and re.fullmatch(r'[0-9a-f]{32}', actual) else nullcontext())
            with guard:
                yield
        finally:
            _CATALOG_WRITE.root = previous


def _generation_lock(project, revision):
    project = _root(project)
    locks = project.parent.parent / '.pyteck/state/project-locks/revisions'
    return locks / project.name / (revision + '.lck')


def _check_name(root, name, directory=None):
    key = name.casefold()
    if any(unicodedata.normalize('NFKC', row['name']).casefold() == key
           and Path(row['directory']) != directory for row in list_projects(root)):
        raise ValueError('同名项目已存在，请换名另存')


def incomplete_transactions(root):
    """Report crash remnants without deleting or treating them as saved data."""
    output = []
    for project in _projects(root).glob('*'):
        if not project.is_dir():
            continue
        marker = project / 'project.json'
        try:
            meta = json.loads(marker.read_text(encoding='utf-8')) if marker.is_file() else {}
        except (OSError, ValueError):
            continue
        committed = {r['id'] for r in meta.get('revisions', [])} | set(meta.get('cleanup_pending', []))
        for path in project.glob('.saving-*'):
            output.append({'directory': str(path), 'kind': 'unfinished-staging'})
        for path in (project / 'revisions').glob('r*'):
            if path.name not in committed:
                output.append({'directory': str(path), 'kind': 'unpublished-revision'})
    return output


@contextmanager
def _project_lock(directory):
    try:
        guard = acquire(directory / 'catalog.lck', 'exclusive', time.monotonic() + 1)
    except WorkspaceLocked as error:
        raise WorkspaceLocked('项目正在被其他保存任务写入，请稍后重试') from error
    with guard:
        yield


def _attachment_path(value):
    if isinstance(value, str) and value in {'analysis-comparison', 'figures'}:
        return value
    if not isinstance(value, str) or not re.fullmatch(r'(?:runs|analysis|comparisons|result-packages)/[\w-]{1,100}', value):
        raise ValueError(f'附件组件ID非法：{value}')
    return value


def _attachment_ids(directory):
    result = {f'{group}/{item.name}' for group in ('runs', 'analysis', 'comparisons', 'result-packages')
              for item in (directory / group).glob('*') if item.is_dir()}
    result.update(name for name in ('analysis-comparison', 'figures') if (directory / name).is_dir())
    return result


def _source_id(path, record):
    # A reused output directory can hold a different batch. A running snapshot
    # contributes a new attachment only when its committed generation changes.
    snapshot = record.get('snapshot', {})
    identity = (snapshot.get('source', str(path)), record.get('created_utc', ''),
                snapshot.get('generation', ''), record if not record.get('created_utc') else None)
    return 'run-' + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]


def _freeze_run(path, root):
    marker = path / 'manifest.json'
    if not _extended(marker).is_file():
        raise ValueError(f'运行附件缺少 manifest.json：{path}')
    record = _read_metadata(marker)
    if record.get('status') == 'running':
        from .live_snapshot import NoCommittedResults, create_completed_snapshot
        try:
            path = create_completed_snapshot(path, workspace=root)
        except NoCommittedResults:
            return None, None
        record = _read_metadata(path / 'manifest.json')
    return path, _source_id(path, record)


def _analysis_id(source):
    report = _read_metadata(source / 'report.json')
    identity = {key: report.get(key) for key in ('numeric_signature', 'settings', 'status')}
    identity['case_id'] = (report.get('case') or {}).get('id')
    if not identity['case_id']:
        identity['source'] = str(source)
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]


def _remove_component(staging, component):
    path = staging / component
    if _extended(path).is_dir():
        _rmtree(path)
    elif _extended(path).exists():
        _unlink(path)


def save_revision(root, name="", *, project=None, expected_revision=None, project_id=None, **kwargs):
    """Serialize catalog name checks, logical revision comparisons and publication."""
    if not project:
        project_id = project_id or uuid.uuid4().hex
    with _repository_write(root, project=project, new_id=project_id):
        if not project:
            name = _safe_name(name)
            _check_name(root, name)
            if expected_revision is not None:
                raise ValueError('新项目不能使用已有修订号')
        return _save_revision(root, name, project=project, expected_revision=expected_revision,
                              project_id=project_id, **kwargs)


def _cleanup_revisions(project, meta):
    pending = []
    revisions = project / 'revisions'
    for name in meta['cleanup_pending']:
        old = revisions / name
        try:
            with acquire(_generation_lock(project, name), 'exclusive', time.monotonic()):
                from .cache_maintenance import contained
                contained(revisions, old)
                if old.is_symlink() or old.is_junction():
                    raise ValueError('修订目录含链接')
                if _extended(old).exists():
                    _rmtree(old)
        except WorkspaceLocked:
            pending.append(name)
        except (OSError, ValueError) as error:
            pending.append(name)
            _LOG.warning('项目已发布，旧修订 %s 清理失败：%s', name, error)
    if pending == meta['cleanup_pending']:
        return
    try:
        atomic_json(project / 'project.json', {**meta, 'cleanup_pending': pending})
    except OSError as error:
        _LOG.warning('项目已发布，待清理清单更新失败：%s', error)


def _prune_dependencies(staging):
    """Remove content no retained metadata or provenance refers to."""
    def collect(value):
        if isinstance(value, str) and value.startswith(PORTABLE_PREFIX + '/dependencies/'):
            yield value.removeprefix(PORTABLE_PREFIX + '/')
        elif isinstance(value, dict):
            for key, item in value.items():
                yield from collect(key)
                yield from collect(item)
        elif isinstance(value, list):
            for item in value:
                yield from collect(item)

    used = {reference for path in _metadata_files(staging) for reference in collect(_read_metadata(path))}
    root = staging / 'dependencies'
    for path in sorted(root.rglob('*'), key=lambda p: len(p.parts), reverse=True):
        if _extended(path).is_file() and path.relative_to(staging).as_posix() not in used:
            _unlink(path)
        elif _extended(path).is_dir() and not any(_extended(path).iterdir()):
            _extended(path).rmdir()
    if _extended(root).is_dir() and not any(_extended(root).iterdir()):
        _extended(root).rmdir()


def _save_revision(root, name="", *, project=None, expected_revision=None, project_id=None, run_output=None,
                  runs=(), analyses=(), comparison=None, postprocessing=None, config=None,
                  include_results=True, include_analysis=True, include_figures=True,
                  remove_components=(), replace_runs=False, replace_snapshot=False, progress=None,
                  attachment_additions=None, confirmed_removed=(), portable=False, run_overlays=None,
                  inputs=None, simulation=None, simulation_revision=None, transaction=None,
                  activate=True):
    """Publish one revision from saved attachments plus additions minus confirmed IDs."""
    def report(completed, message):
        if progress:
            progress(completed, 7, message)

    report(0, '正在检查项目版本与保存位置')
    root = _root(root)
    if replace_runs:
        raise ValueError('请按附件 ID 确认移除，不能隐式替换全部运行')
    explicit = {_attachment_path(key): Path(value).resolve() for key, value in (attachment_additions or {}).items()}
    removed_ids = sorted({_attachment_path(value) for value in confirmed_removed})
    remove_components = tuple(remove_components)
    if set(remove_components) - {'runs', 'analysis', 'analysis-comparison', 'figures', 'postprocessing', 'draft.yaml'}:
        raise ValueError('未知保存组件')
    project_dir = _project_dir(root, project) if project else None
    new_project = project_dir is None
    if new_project:
        project_id = project_id or uuid.uuid4().hex
        if not re.fullmatch(r'[0-9a-f]{32}', str(project_id)):
            raise ValueError('预分配项目ID必须是32位小写UUID十六进制串')
        project_dir = _projects(root) / project_id
        if project_dir.exists():
            raise ValueError('预分配项目目录已存在，请检查迁移事务记录')
        meta = {"schema_version": SCHEMA_VERSION, "project_id": project_id, "name": name,
                "created_utc": datetime.now(timezone.utc).isoformat(), "latest_revision": None, "revisions": []}
    else:
        meta = _read_metadata(project_dir / 'project.json')
        _check_revision(meta, expected_revision)
        _require_v3(meta)
        if name:
            name = _safe_name(name)
            _check_name(root, name, project_dir)
        project_id = meta.get('project_id', project_dir.name)

    previous = open_revision(project_dir) if not new_project else None
    old_info = revision_info(previous) if previous is not None else {}
    document = v3.state(_read_metadata(previous / v3.STATE_FILE) if previous is not None else None)
    v3_enabled = meta['schema_version'] == SCHEMA_VERSION
    if v3_enabled and simulation is None and not document['simulations'] and config is None:
        v3.update(document, {}, None)
    if simulation is not None:
        updated_sim = v3.update(document, simulation, simulation_revision, activate=activate)
    existing = _attachment_ids(previous) if previous is not None else set()
    identities = dict(old_info.get('attachment_sources', {}))
    removed_sources = set(old_info.get('removed_attachment_sources', ()))
    sources = dict(explicit)
    legacy_ids = set()
    primary = primary_key = None
    no_commits = False
    if include_results:
        if run_output:
            primary, identity = _freeze_run(Path(run_output).resolve(), root)
            no_commits = primary is None
            if primary is not None and identity not in removed_sources:
                key = next((key for key, value in identities.items() if key.startswith('runs/') and value == identity), None)
                key = key or ('runs/main' if not any(item.startswith('runs/') for item in existing | sources.keys())
                              else 'runs/' + identity)
                if key in sources and sources[key] != primary:
                    raise ValueError(f'重复提供附件 ID：{key}')
                sources[key] = primary
                primary_key = key
                legacy_ids.add(key)
                identities[key] = identity
        for index, item in enumerate(runs):
            label, value = ((item.get('id') or item.get('name') or f'run-{index:03d}', item.get('path'))
                            if isinstance(item, dict) else (f'run-{index:03d}', item))
            if value:
                key = _attachment_path(f'runs/{label}')
                sources.setdefault(key, Path(value).resolve())
    if include_analysis:
        previous_analyses = {}
        if previous:
            previous_analyses = {(identities.get(key) or _analysis_id(previous / key)): key for key in sorted(existing)
                                 if key.startswith('analysis/') and _extended(previous / key / 'report.json').is_file()}
        identities.update({key: value for value, key in previous_analyses.items()})
        for index, item in enumerate(analyses):
            analysis = Path(item).resolve()
            identity = _analysis_id(analysis)
            if identity not in previous_analyses and identity not in removed_sources:
                key = f'analysis/{index:03d}' if not existing and f'analysis/{index:03d}' not in sources else f'analysis/{identity}'
                sources.setdefault(key, analysis)
                previous_analyses[identity] = key
                identities[key] = identity
        if comparison:
            directory = Path(comparison).resolve()
            identity = hashlib.sha256(json.dumps(_fingerprint(directory), sort_keys=True).encode()).hexdigest()[:20]
            key = next((key for key, value in identities.items() if value == identity), None)
            key = key or ('comparisons/' + identity if 'analysis-comparison' in existing else 'analysis-comparison')
            if identity not in removed_sources:
                sources.setdefault(key, directory)
                identities[key] = identity
    overlays = {_attachment_path(key): Path(value).resolve() for key, value in (run_overlays or {}).items()}
    if postprocessing and primary_key:
        overlays[primary_key] = Path(postprocessing).resolve()
    elif postprocessing and include_figures and (Path(postprocessing) / 'figures').is_dir():
        sources.setdefault('figures', Path(postprocessing).resolve() / 'figures')
    elif not include_results and include_figures and run_output and (Path(run_output) / 'figures').is_dir():
        sources.setdefault('figures', Path(run_output).resolve() / 'figures')

    removed = set(removed_ids) | set(remove_components)
    removed_sources.update(identity for key, identity in identities.items()
                           if key in removed or key.split('/')[0] in removed)
    sources = {key: value for key, value in sources.items() if key not in removed and key.split('/')[0] not in removed}
    overlays = {key: value for key, value in overlays.items() if key not in removed and key.split('/')[0] not in removed}
    copied_directories = [*sources.values(), *overlays.values()] + ([previous] if previous is not None else [])
    estimate = sum(_extended(p).stat().st_size for directory in copied_directories for p in directory.rglob('*')
                   if _extended(p).is_file() and not p.is_symlink())
    estimate += sum(Path(path).stat().st_size for paths in (inputs or {}).values()
                    for path in (paths if isinstance(paths, (list, tuple)) else [paths]) if Path(path).is_file())
    if shutil.disk_usage(root).free < estimate + 1024 * 1024:
        raise ValueError('磁盘可用空间不足，保存未开始')

    revision_id = _next_revision_id(project_dir, _logical_revision(meta))
    revision = project_dir / 'revisions' / revision_id
    project_dir.mkdir(parents=True, exist_ok=not new_project)
    staging = None
    published = placed = False
    try:
        staging = Path(tempfile.mkdtemp(prefix='.saving-', dir=project_dir))
        report(1, '正在复制项目、结果与分析文件')
        if previous is not None:
            _copy_tree(previous, staging, preserve=True)
            _unlink(staging / 'revision.json', missing_ok=True)
        for key in sorted(removed):
            _remove_component(staging, key)
        path_mappings = {}
        for key, item in sources.items():
            if key.startswith('runs/') and key not in legacy_ids:
                item, identity = _freeze_run(item, root)
                if item is None:
                    no_commits = True
                    continue
                identities[key] = identity
            target = staging / key
            _remove_component(staging, key)
            _copy_tree(item, target)
            path_mappings[key] = [(str(item), f'{PORTABLE_PREFIX}/{key}')]
        for key, directory in overlays.items():
            target = staging / key
            if not key.startswith('runs/') or not _extended(target / 'manifest.json').is_file():
                raise ValueError(f'找不到待更新图表或评分的运行附件：{key}')
            if include_figures:
                _remove_component(staging, key + '/figures')
            _copy_tree(directory, target)
            path_mappings.setdefault(key, []).append((str(directory), f'{PORTABLE_PREFIX}/{key}'))
        if config is not None:
            import yaml
            _extended(staging / 'draft.yaml').write_text(yaml.safe_dump(_legacy_portable_config(config), allow_unicode=True, sort_keys=False), encoding='utf-8')
        if not include_figures or 'figures' in removed:
            for a_file in list(staging.rglob('*')):
                if _extended(a_file).is_file() and a_file.suffix.lower() in {'.png', '.pdf', '.svg'}:
                    old = previous / a_file.relative_to(staging) if previous is not None else None
                    if 'figures' in removed or old is None or not _extended(old).is_file():
                        _unlink(a_file)
                    else:
                        _copy_file(old, a_file)

        report(2, '正在校验并归档独立依赖文件')
        missing = []
        for key, mapping in path_mappings.items():
            paths = list(_metadata_files(staging / key))
            _bundle_dependencies(staging, mapping, paths=paths)
        draft = staging / 'draft.yaml'
        draft_mapping = []
        if _extended(draft).is_file():
            missing = _bundle_dependencies(staging, draft_mapping, paths=[draft], draft=not portable)

        report(3, '正在记录项目与成果归属')
        for key in path_mappings:
            component = staging / key
            artifacts = [component / 'manifest.json', component / 'report.json', *component.rglob('ownership.json')]
            for artifact in artifacts:
                if _extended(artifact).is_file():
                    atomic_json(artifact, {**_read_metadata(artifact), 'project_id': project_id})

        report(4, '正在更新归档文件的引用路径')
        for key, mapping in path_mappings.items():
            _rewrite_files(staging / key, mapping)
        if _extended(draft).is_file():
            _rewrite_files(staging, draft_mapping, paths=[draft])
        for key in (sources.keys() & existing & path_mappings.keys()) - overlays.keys():
            if _inventory(staging / key) != _inventory(previous / key):
                raise ValueError(f'附件 ID 已存在且内容不同：{key}')
        if removed:
            _prune_dependencies(staging)
            for group in ('runs', 'analysis', 'comparisons', 'result-packages'):
                container = staging / group
                if _extended(container).is_dir() and not any(_extended(container).iterdir()):
                    _extended(container).rmdir()

        report(5, '正在计算文件完整性校验值')
        attachments = _attachment_ids(staging)
        if v3_enabled:
            supplied = [(kind, path) for kind, values in (inputs or {}).items()
                        for path in (values if isinstance(values, (tuple, list)) else [values])]
            _, missing_supplied = v3.capture(staging, document, supplied)
            if missing_supplied:
                raise ValueError('Input file is missing')
            if config is not None:
                frozen = _read_metadata(draft)
                captured, _ = v3.capture(staging, document, v3.config_files(frozen), portable_ref=True)
                definition = v3.legacy_definition(frozen)
                if simulation is None:
                    active = next((item for item in document['simulations']
                                   if item['simulation_id'] == document['active_simulation_id']), None)
                    if active:
                        definition['simulation_id'] = active['simulation_id']
                    definition['required_inputs'] = sorted(set(captured.values()))
                    updated_sim = v3.update(document, definition, active['revision'] if active else None)
                else:
                    for key in ("draft", "applied", "selection"):
                        updated_sim[key] = definition[key]
                    updated_sim["required_inputs"] = sorted(set(updated_sim["required_inputs"]) | set(captured.values()))
                updated_sim['missing_inputs'] = [{"reference": Path(path).name} for path in missing]
            document['attachments'] = sorted(attachments)
            atomic_json(staging / v3.STATE_FILE, document)
            missing += [entry for item in document['simulations']
                        for entry in v3.missing_references(document, item)
                        if entry not in item.get('missing_inputs', ())]
        inventory = _inventory(staging)
        removed_sources.difference_update(identities[key] for key in explicit.keys() & sources.keys() & identities.keys())
        external = _external_references(staging)
        info = {"schema_version": meta["schema_version"], "revision_id": revision_id,
                "project_id": project_id, "created_utc": datetime.now(timezone.utc).isoformat(),
                "components": sorted(p.name for p in staging.iterdir() if p.name != 'revision.json'),
                "attachments": sorted(attachments),
                "attachment_sources": {key: identities[key] for key in sorted(attachments & identities.keys())},
                "removed_components": sorted(removed), "removed_attachment_sources": sorted(removed_sources),
                "missing_inputs": missing,
                "ready": not missing, "portable": not external and not missing,
                "fingerprint": {key: record[1] for key, record in inventory.items()},
                "file_sizes": {key: record[0] for key, record in inventory.items()}}
        atomic_json(staging / 'revision.json', info)
        _verify_revision(staging, revision_id, project_id, require_portable=portable, verify_references=True)
        if previous is not None and all(info[key] == old_info.get(key) for key in
                ('fingerprint', 'attachments', 'attachment_sources', 'removed_attachment_sources',
                 'ready', 'missing_inputs', 'portable')) and (not name or name == meta['name']):
            if replace_snapshot and meta.get('cleanup_pending'):
                _cleanup_revisions(project_dir, meta)
            report(7, '项目内容未变化，已确认现有保存版本')
            return previous

        revision.parent.mkdir(parents=True, exist_ok=True)
        from .cache_maintenance import contained
        contained(project_dir, revision.parent)
        report(6, '正在提交项目版本')
        _publish_directory(staging, revision)
        placed = True
        meta['latest_revision'] = meta['logical_revision'] = revision_id
        record = {'id': revision_id, 'created_utc': info['created_utc'],
                  'directory': f'revisions/{revision_id}', 'components': info['components']}
        if replace_snapshot:
            pending = set(meta.get('cleanup_pending', [])) | {item['id'] for item in meta['revisions']}
            meta['cleanup_pending'] = sorted(name for name in pending if _REVISION_ID.fullmatch(name))
            meta['revisions'] = [record]
        else:
            meta['revisions'].append(record)
        if v3_enabled:
            meta.update(document, revision=revision_id)
        if name:
            meta['name'] = name
        _queue_pointer(root, project_dir, meta, transaction, placed=revision,
                       new_project=new_project)
        published = True
        try:
            report(7, '草稿已保存，暂无新增已提交结果' if no_commits else '项目版本保存完成')
        except Exception as error:
            _LOG.warning('项目已保存，进度通知失败：%s', error)
        return revision
    finally:
        if staging is not None and _extended(staging).is_dir():
            _rmtree(staging, ignore_errors=True)
        if placed and not published:
            _rmtree(revision, ignore_errors=True)
        if new_project and not published:
            _rmtree(project_dir, ignore_errors=True)


def list_projects(root):
    result = []
    for marker in (_projects(root)).glob("*/project.json"):
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            directory = marker.parent
            result.append({"directory": str(directory), "project_id": data.get("project_id", directory.name),
                           "name": data.get("name", directory.name), "latest_revision": data.get("latest_revision"),
                           "logical_revision": _logical_revision(data),
                           "revisions": list(data.get("revisions", [])),
                           "mtime": marker.stat().st_mtime})
        except (OSError, ValueError, TypeError):
            continue
    return sorted(result, key=lambda item: -item["mtime"])


def _revision_path(project, metadata, revision):
    revision = revision or metadata.get('latest_revision')
    if not revision or not _REVISION_ID.fullmatch(str(revision)):
        raise ValueError('项目没有有效修订')
    if revision not in {record.get('id') for record in metadata.get('revisions', [])}:
        raise ValueError('该修订尚未完成发布，不能作为已保存项目打开')
    target = project / 'revisions' / revision
    from .cache_maintenance import contained
    contained(project, target)
    return target


def _verify_revision(directory, revision, project_id, *, require_portable=False, verify_references=False):
    if not _extended(directory / 'revision.json').is_file():
        raise ValueError(f'找不到项目修订：{revision}')
    _reject_links(directory)
    info = _read_metadata(directory / 'revision.json')
    if info.get('revision_id') != revision or info.get('project_id', project_id) != project_id:
        raise ValueError('修订身份不一致')
    if verify_references and ('fingerprint' not in info or (require_portable and 'file_sizes' not in info)):
        raise ValueError('缺少修订文件校验清单')
    if 'fingerprint' in info or 'file_sizes' in info:
        inventory = _inventory(directory)
        if (('file_sizes' in info and info['file_sizes'] != {key: item[0] for key, item in inventory.items()})
                or ('fingerprint' in info and info['fingerprint'] != {key: item[1] for key, item in inventory.items()})):
            raise ValueError('项目修订文件缺失或内容校验失败')
    if info.get('schema_version') == SCHEMA_VERSION:
        v3.validate(_read_metadata(directory / v3.STATE_FILE), directory)
    if require_portable and info.get('portable') is False:
        raise ValueError('可移植归档的必需依赖缺失')
    if verify_references or require_portable:
        external = _external_references(directory)
        if require_portable and external:
            raise ValueError(f'可移植归档的必需依赖缺失或未归档：{external[0]}')
    return info


def _external_references(directory):
    missing = set()
    for path in _metadata_files(directory):
        for reference, required in _dependencies(_read_metadata(path)):
            if reference.startswith(PORTABLE_PREFIX + '/'):
                if not _extended(_portable_file(directory, reference)).is_file():
                    raise ValueError(f'结果依赖缺失：{reference}')
            elif required:
                missing.add(reference)
    return sorted(missing)


@contextmanager
def pin_revision(project, revision=None, *, with_metadata=False, offline=False):
    """Pin a generation through actual I/O; offline copies must be immutable."""
    directory = Path(project).resolve()
    root = directory.parent.parent
    managed = os.path.normcase(directory.parent.name) == 'projects' and not offline
    if not hasattr(_LOCAL_PINS, 'active'):
        _LOCAL_PINS.active = Counter()
    local = _LOCAL_PINS.active
    if revision is not None and not with_metadata:
        requested = directory / 'revisions' / str(revision)
        if requested in local:
            yield requested
            return
    catalog = nullcontext()
    if managed and getattr(_CATALOG_WRITE, 'root', None) != root:
        catalog = acquire(_catalog_directory(root) / 'catalog.lck', 'shared', time.monotonic() + 1)
    with ExitStack() as lifetime:
        with catalog:
            marker = directory / 'project.json'
            if not marker.is_file():
                raise ValueError('不是有效项目')
            metadata = _read_metadata(marker)
            target = _revision_path(directory, metadata, revision)
            if managed:
                lifetime.enter_context(acquire(_generation_lock(directory, target.name), 'shared',
                                               time.monotonic()))
        _verify_revision(target, target.name, metadata.get('project_id', directory.name))
        local[target] += 1
        with _REPOSITORY_GUARD:
            _READ_PINS[target] += 1
        try:
            yield (target, metadata) if with_metadata else target
        finally:
            local[target] -= 1
            if not local[target]:
                del local[target]
            with _REPOSITORY_GUARD:
                _READ_PINS[target] -= 1
                if not _READ_PINS[target]:
                    del _READ_PINS[target]


def open_revision(project, revision=None):
    """Validate and resolve a revision. Long readers use pin_revision instead."""
    with pin_revision(project, revision) as target:
        return target


def revision_info(revision):
    path = Path(revision).resolve()
    data = json.loads((path / "revision.json").read_text(encoding="utf-8"))
    return {**data, "directory": str(path)}


def run_directories(revision):
    path = Path(revision).resolve() / "runs"
    return sorted(str(item) for item in path.iterdir() if item.is_dir()) if path.is_dir() else []


def project_for_revision(revision):
    path = Path(revision).resolve()
    if path.parent.name != "revisions":
        return None
    project = path.parent.parent
    return project if (project / "project.json").is_file() else None


def rename_project(root, project, name, *, expected_revision=None, transaction=None):
    name = _safe_name(name)
    with _repository_write(root, project=project):
        directory = _project_dir(root, project)
        meta = _read_metadata(directory / 'project.json')
        _check_revision(meta, expected_revision)
        _require_v3(meta)
        _check_name(root, name, directory)
        if meta.get('name') != name:
            meta.update(name=name, logical_revision=_next_revision_id(directory, _logical_revision(meta)))
            meta['revision'] = meta['logical_revision']
            _queue_pointer(root, directory, meta, transaction)
    return directory


def restore_revision(root, project, revision, *, expected_revision=None):
    """Restore historical content by publishing a new immutable revision."""
    with _repository_write(root, project=project):
        directory = _project_dir(root, project)
        meta = _read_metadata(directory / 'project.json')
        _check_revision(meta, expected_revision)
        _require_v3(meta)
        with pin_revision(directory, revision) as source:
            new_id = _next_revision_id(directory, _logical_revision(meta))
            target = directory / 'revisions' / new_id
            staging = Path(tempfile.mkdtemp(prefix='.saving-', dir=directory))
            placed = False
            try:
                _copy_tree(source, staging, preserve=True)
                info = _read_metadata(staging / 'revision.json')
                info.update(revision_id=new_id, restored_from=source.name,
                            created_utc=datetime.now(timezone.utc).isoformat())
                atomic_json(staging / 'revision.json', info)
                _verify_revision(staging, new_id, meta.get('project_id', directory.name), verify_references=True)
                _publish_directory(staging, target)
                placed = True
                meta['latest_revision'] = meta['logical_revision'] = new_id
                meta['revisions'].append({'id': new_id, 'directory': f'revisions/{new_id}',
                                          'created_utc': info['created_utc'], 'components': info['components']})
                meta.update(_read_metadata(target / v3.STATE_FILE), revision=new_id)
                atomic_json(directory / 'project.json', meta)
            except Exception:
                if placed:
                    _rmtree(target, ignore_errors=True)
                raise
            finally:
                if _extended(staging).is_dir():
                    _rmtree(staging, ignore_errors=True)
        _notify_index(root)
    return target


def export_revision(project, destination, *, revision=None):
    """Export one pinned revision as a self-contained v2 project directory."""
    destination = Path(destination).resolve()
    with pin_revision(project, revision, with_metadata=True) as (source, metadata):
        if _extended(destination).exists() or destination.is_relative_to(Path(project).resolve()):
            raise ValueError('导出目标必须是项目以外的新目录')
        project_id = metadata.get('project_id', Path(project).name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix='.saving-', dir=destination.parent))
        try:
            copy = staging / 'revisions' / source.name
            _copy_tree(source, copy, preserve=True)
            _verify_revision(copy, source.name, project_id, require_portable=True)
            records = [record for record in metadata['revisions'] if record['id'] == source.name]
            logical = _logical_revision(metadata) if source.name == metadata['latest_revision'] else source.name
            pointer = {**metadata, 'latest_revision': source.name,
                       'logical_revision': logical, 'revisions': records, 'cleanup_pending': []}
            if pointer.get('schema_version') == SCHEMA_VERSION:
                pointer.update(_read_metadata(copy / v3.STATE_FILE), revision=logical)
            atomic_json(staging / 'project.json', pointer)
            with _repository_guard(destination.parent):
                if _extended(destination).exists():
                    raise ValueError('导出目标已存在')
                _publish_directory(staging, destination)
        finally:
            if _extended(staging).is_dir():
                _rmtree(staging, ignore_errors=True)
    return destination


def materialize_revision(revision, workspace, *, progress=None):
    """Copy a revision into a session view and resolve its relative references.

    The immutable revision is never edited. The caller may pass the resulting
    view to legacy loaders that require absolute history/mechanism paths.
    """
    source = Path(revision).resolve()
    project = project_for_revision(source)
    context = pin_revision(project, source.name) if project is not None else nullcontext(source)
    with context as pinned:
        return _materialize_revision(pinned, workspace, progress)


def _materialize_revision(source, workspace, progress):
    def report(done, message):
        if progress:
            progress(int(done), 100, message)
    report(0, '正在校验项目文件…')
    # Report real copy progress; do not manufacture a timer for large projects.
    total = sum(1 for path in source.rglob('*') if _extended(path).is_file() and path.name != 'revision.json') if progress else 0
    copied = 0
    def copy_file(path, output):
        nonlocal copied
        result = _copy_file(path, output)
        copied += 1
        report(5 + 70*copied/max(total, 1), f'正在载入项目文件 {copied}/{total} · {Path(path).name}')
        return result
    report(5, '正在准备项目工作副本…')
    views = Path(workspace).resolve() / 'views'
    views.mkdir(parents=True, exist_ok=True)
    target = Path(tempfile.mkdtemp(prefix=source.name + '-', dir=views))
    try:
        shutil.copytree(source, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("revision.json"),
                        copy_function=copy_file if progress else _copy_file)
        def materialize(value):
            if isinstance(value, dict):
                return {key: ({materialize(k): materialize(v) for k, v in item.items()}
                              if key == 'dataset_configs' else item if key in _BINDINGS else materialize(item))
                        for key, item in value.items()}
            if isinstance(value, list):
                return [materialize(item) for item in value]
            if isinstance(value, str) and value.startswith(PORTABLE_PREFIX + '/'):
                resolved = (target / value[len(PORTABLE_PREFIX) + 1:]).resolve()
                if not resolved.is_relative_to(target):
                    raise ValueError('修订路径越界')
                return str(resolved)
            return value
        metadata_paths = [path for path in target.rglob('*') if _extended(path).is_file() and
            path.name != v3.STATE_FILE and (path.suffix == '.json' or path.name in {'draft.yaml', 'config.yaml', 'precheck-config.yaml', 'figure.yaml', 'scoring.yaml'})]
        for index, path in enumerate(metadata_paths):
            report(75 + 25*index/max(len(metadata_paths), 1), f'正在恢复项目路径与设置 · {path.name}')
            try:
                if path.suffix == '.json':
                    record = materialize(json.loads(_extended(path).read_text(encoding='utf-8')))
                    if path.name == "manifest.json" and path.parent.parent == target / "runs":
                        if record.get("execution", {}).get("dispatch_protocol") == 1:
                            # A verified revision carries the committed projection. Its
                            # historical receipts still bind the original history paths.
                            record["execution"]["dispatch_projection"] = "revision"
                    _write_json_portable(path, record)
                else:
                    import yaml
                    data = _read_metadata(path)
                    _extended(path).write_text(yaml.safe_dump(materialize(data), allow_unicode=True, sort_keys=False), encoding='utf-8')
            except (OSError, ValueError, TypeError) as error:
                raise ValueError(f'修订元数据无法物化：{path}') from error
        report(100, '项目工作副本已载入')
        return target
    except Exception:
        if _extended(target).is_dir():
            _rmtree(target, ignore_errors=True)
        raise


def _legacy_portable_config(config):
    # Keep the historical configuration dialect for the existing Streamlit panel.
    config = dict(config)
    solver = dict(config.get("solver", {}))
    solver.pop("_backend_runtime", None)
    if isinstance(solver.get("chemkin"), dict):
        solver["chemkin"] = {key: value for key, value in solver["chemkin"].items() if key == "version"}
    if "solver" in config:
        config["solver"] = solver
    return config


def _require_v3(meta):
    if meta.get('schema_version') != SCHEMA_VERSION:
        raise WorkspaceError('LegacyWriteDisabled', phase='project', message='Open v2 read-only or save as v3.')


def open_project(project):
    """Read a detached v3 definition or an explicitly read-only v2 projection."""
    with pin_revision(project, with_metadata=True) as (revision, meta):
        if meta.get("schema_version") == SCHEMA_VERSION:
            definition = _read_metadata(revision / v3.STATE_FILE)
            if any(meta.get(key) != definition[key] for key in v3.FIELDS):
                raise ValueError("Project pointer and revision definition disagree")
            return {**meta, **definition, "read_only": False}
        if meta.get("schema_version") != 2:
            raise ValueError("Unsupported project schema")
        draft = revision / 'draft.yaml'
        config = _read_metadata(draft) if draft.is_file() else {}
        info = revision_info(revision)
        document = v3.legacy_state(config, info.get('attachments', sorted(_attachment_ids(revision))),
                                   meta.get('project_id', Path(project).name))
        return {**meta, **document, "read_only": True, "revision": _logical_revision(meta)}


def _queue_pointer(root, project, meta, transaction, *, placed=None, new_project=False):
    if transaction is None:
        _apply_pointer(root, project, meta)
        return
    transaction.publish_project(project.name, meta)
    if placed:
        def rollback():
            _rmtree(project if new_project else placed, ignore_errors=True)
        transaction.rollback_actions.append(rollback)


def _apply_pointer(root, project, meta):
    atomic_json(project / 'project.json', meta)
    if meta.get('cleanup_pending'):
        _cleanup_revisions(project, meta)
    _notify_index(root)


def replay_project_publication(root, project_id, meta):
    """Replay a SQLite-committed project pointer before exposing its receipt."""
    if not re.fullmatch(r'[0-9a-f]{32}', project_id) or meta.get('project_id') != project_id:
        raise ValueError('Invalid project publication identity')
    project = _projects(root) / project_id
    from .cache_maintenance import contained
    contained(_projects(root), project)
    target = _revision_path(project, meta, None)
    _verify_revision(target, target.name, project_id, verify_references=True)
    with _project_lock(_catalog_directory(root)), acquire(project_lock(root, project_id),
                                                         'exclusive', time.monotonic()):
        _apply_pointer(root, project, meta)


def save_project_as(root, source, name, *, mode="with_all_saved_batches", selected=(),
                    transaction=None, cancel=None):
    from .project_archive import save_project_as as save_copy
    return save_copy(root, source, name, mode=mode, selected=selected,
                     transaction=transaction, cancel=cancel)


def _reject_reparse(path):
    attributes = Path(path).lstat()
    import stat

    if stat.S_ISLNK(attributes.st_mode) or getattr(attributes, 'st_file_attributes', 0) & 0x400:
        raise ValueError(f'成果含链接：{path}')


def _durable_move(source, destination, *, replace=False):
    source, destination = Path(source), Path(destination)
    if os.name == 'nt':
        from .workspace_locks import C, W, _api, _kernel
        move = _api(_kernel, 'MoveFileExW', W.BOOL, W.LPCWSTR, W.LPCWSTR, W.DWORD)
        flags = 0x8 | (0x1 if replace else 0)  # WRITE_THROUGH; COPY_ALLOWED is deliberately absent.
        if not move(str(_extended(source)), str(_extended(destination)), flags):
            raise C.WinError(C.get_last_error())
        return
    if source.is_dir():
        for directory, _, _ in os.walk(source, topdown=False):
            _sync_directory(directory)
    if replace:
        os.replace(source, destination)
    else:
        source.rename(destination)
    for path in {destination.parent, source.parent}:
        _sync_directory(path)


def _sync_directory(directory):
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def attach_result_package(root, project, expected_revision, source, generation, *, transaction):
    """Attach a verified copy as an opaque package, leaving its checksum manifest intact."""
    from .result_package import export_result
    root = Path(root)
    with tempfile.TemporaryDirectory(prefix="attach-", dir=root / ".pyteck") as scratch:
        folder = Path(scratch)
        head = export_result(source, folder / "result.ptresult.zip")
        if head["status"] != "ready" or head["generation"] != generation:
            raise ValueError("The result package generation failed revalidation")
        return save_revision(root, project=project, expected_revision=expected_revision,
                             attachment_additions={f"result-packages/{generation}": folder},
                             transaction=transaction)
