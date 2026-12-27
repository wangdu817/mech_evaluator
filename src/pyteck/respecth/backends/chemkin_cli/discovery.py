"""Bounded read-only discovery of local Windows Chemkin installations."""

from collections.abc import Mapping
from dataclasses import dataclass, field
import os
from pathlib import Path
import re

from ...models import digest
from ..config import _chemkin_cli_location, _validate_chemkin_cli_options
from .capabilities import COMMON_FILES, MODEL_PROGRAMS, REQUIRED_FILES, capability_matrix, model_files
from .environment import inspect_components, script_versions


_RELEASE = re.compile(r'v([0-9]{3})', re.IGNORECASE)
_ENV = re.compile(r'(AWP_ROOT([0-9]{3})|ANSYS([0-9]{3})_DIR)', re.IGNORECASE)
_REACTOR_EXES = {exe.casefold() for exe in MODEL_PROGRAMS.values()}
_SETUP = 'run_chemkin_env_setup.bat'
_RUNTIME = (
    'run_chemkin_env_setup_part2.bat', 'auroradll.dll', 'chemdll.dll', 'KINeticsdll.dll',
    'xerces-c_3_2.dll', 'trandll.dll', 'premixdll.dll', 'creslafdll.dll',
)
_COMPONENTS = {name: f'bin/{name}' for name in (*REQUIRED_FILES, *_RUNTIME)}
_COMPONENTS['chemkindata.dtd'] = 'data/chemkindata.dtd'
_BUILD_FILES = (*COMMON_FILES[:2], 'run_chemkin_env_setup_part2.bat')


@dataclass
class _Inspection:
    report: dict
    root: Path | None = field(default=None, repr=False)
    paths: dict = field(default_factory=dict, repr=False)


def _layout(path, source):
    """Normalize a known layout without climbing or searching unrelated parents."""
    if path.suffix.casefold() == '.exe':
        if path.name.casefold() not in _REACTOR_EXES or path.parent.name.casefold() != 'bin':
            return None
        if path.is_symlink() or not path.is_file():
            return None
        path = path.parent
    if path.name.casefold() == 'bin':
        if path.parent.name.casefold() != 'chemkin.win64':
            return None
        path = path.parent
    if path.name.casefold() == 'chemkin.win64':
        if path.parent.name.casefold() != 'reaction':
            return None
        root, home = path.parent.parent, path
    elif path.name.casefold() == 'reaction':
        root, home = path.parent, path / 'chemkin.win64'
    else:
        # ANSYS###_DIR commonly names the ANSYS sibling of reaction.
        root = path.parent if source == 'environment' and path.name.casefold() == 'ansys' else path
        home = root / 'reaction' / 'chemkin.win64'
    return root, home


def _empty(source, requested, reason, code='installation_missing'):
    return _Inspection({
        'code': code, 'reason': reason, 'source': source, 'requested_version': requested,
        'directory_version': None, 'actual_version': None, 'version_evidence': {},
        'install_layout': None, 'build_id': None,
        'components': {name: {'relative_path': path, 'present': False, 'sha256': None,
                              'reason': 'not_inspected'} for name, path in _COMPONENTS.items()},
        'missing': list(REQUIRED_FILES), 'capabilities': capability_matrix({}, reason),
    })


def _inspect(path, source, requested, model, hint_version=None):
    try:
        layout = _layout(path, source)
        if layout is None:
            return _empty(source, requested, 'unsupported_location_layout')
        logical_root, home = layout
        root = logical_root.resolve(strict=True)
        resolved_home = home.resolve(strict=True)
        if not resolved_home.is_dir() or resolved_home != root / 'reaction' / 'chemkin.win64':
            return _empty(source, requested, 'invalid_installation_directory')
    except (OSError, RuntimeError, ValueError):
        return _empty(source, requested, 'path_missing_or_unreadable')

    components, paths = inspect_components(root, resolved_home, _COMPONENTS)
    declarations, env_issue = script_versions(paths.get(_SETUP), components[_SETUP]['sha256'])
    directory_versions = set()
    for path_name in (logical_root.name, root.name):
        matched = _RELEASE.fullmatch(path_name)
        if matched:
            directory_versions.add(matched[1])
    actual = declarations[0] if len(declarations) == 1 else None
    expected = directory_versions | {version for version in (requested, hint_version) if version}
    if len(declarations) > 1 or len(expected) > 1 or (expected and actual and actual not in expected):
        version_status = 'version_mismatch'
    elif actual is None:
        version_status = env_issue
    else:
        version_status = None

    missing = [name for name in REQUIRED_FILES if name not in paths]
    model_missing = set(missing) & set(model_files(model)) if model else set(missing)
    if version_status == 'version_mismatch':
        code, reason = version_status, version_status
    elif model_missing:
        code, reason = 'installation_missing', 'components_missing'
    elif version_status:
        code, reason = 'environment_failed', version_status
    else:
        code, reason = 'ok', 'read_only_discovery'
    build_id = digest({'release': actual, 'files': {
        name: components[name]['sha256'] for name in _BUILD_FILES
    }}) if actual else None
    report = {
        'code': code, 'reason': reason, 'source': source, 'requested_version': requested,
        'directory_version': sorted(directory_versions)[0] if len(directory_versions) == 1 else None,
        'actual_version': actual,
        'version_evidence': {'directory': sorted(directory_versions), 'source_hint': hint_version,
                             'setup_script': declarations, 'runtime_observed': False},
        'install_layout': {'root': '<local-install>', 'bin': 'reaction/chemkin.win64/bin'},
        'build_id': build_id, 'components': components, 'missing': missing,
        'capabilities': capability_matrix(components, version_status),
    }
    return _Inspection(report, root, paths)


def _version_order(item):
    version, _ = item
    return len(version), version


def _candidate_locations(version, bindings, environ):
    # Keep precedence between sources and sort descending within each source.
    if bindings:
        entries = [(key, value) for key, value in bindings.items()
                   if isinstance(key, str) and re.fullmatch(r'[0-9]{3}', key)]
        for key, value in sorted(entries, key=_version_order, reverse=True):
            if version in (None, key):
                yield 'local_binding', key, value
    roots = []
    for key, value in environ.items():
        match = _ENV.fullmatch(key)
        if match:
            code = match[2] or match[3]
            if version in (None, code):
                roots.append((code, (key.upper(), value)))
    for key, (_, value) in sorted(roots, key=lambda item: (_version_order(item), item[1][0]), reverse=True):
        yield 'environment', key, value

    program_files = next((value for key, value in environ.items() if key.casefold() == 'programfiles'), None)
    try:
        root = _chemkin_cli_location(program_files, None)
        folders = (Path(root) / 'ANSYS Inc').glob('v*') if root else ()
        entries = [(match[1], folder) for folder in folders
                   if (match := _RELEASE.fullmatch(folder.name)) and version in (None, match[1])]
    except (OSError, RuntimeError, ValueError):
        entries = []
    for key, folder in sorted(entries, key=_version_order, reverse=True):
        yield 'program_files', key, folder


def _discover(options=None, *, model=None, bindings=None, environ=None, base=None, config_origin='local'):
    """Internal handoff for a future process adapter. Paths stay out of public receipts."""
    if model is not None and (not isinstance(model, str) or model not in MODEL_PROGRAMS):
        failure = _empty(None, None, 'unknown_model', 'unsupported_model')
        return failure, [failure], False
    if config_origin not in ('local', 'imported'):
        failure = _empty(None, None, 'invalid_config_origin', 'input_invalid')
        return failure, [failure], False
    options = {} if options is None else options
    external_ignored = (config_origin == 'imported' and isinstance(options, dict)
                        and options.get('location') is not None)
    if external_ignored:
        options = {key: value for key, value in options.items() if key != 'location'}
    try:
        options = _validate_chemkin_cli_options(options, base)
    except ValueError as error:
        failure = _empty('explicit' if isinstance(options, dict) and 'location' in options else None,
                         None, str(error), 'input_invalid')
        return failure, [failure], external_ignored
    requested = options.get('version')
    location = options.get('location')
    if location is not None:
        selected = _inspect(Path(location), 'explicit', requested, model)
        return selected, [selected], external_ignored

    if bindings is not None and not isinstance(bindings, Mapping):
        failure = _empty(None, requested, 'invalid_local_bindings', 'input_invalid')
        return failure, [failure], external_ignored
    candidates = []
    seen = set()
    for source, hint, path in _candidate_locations(requested, bindings, os.environ if environ is None else environ):
        try:
            location = _chemkin_cli_location(path, base)
        except ValueError:
            location = None
        if location is None:
            candidates.append(_empty(source, requested, 'invalid_candidate_location'))
            continue
        selected = _inspect(Path(location), source, requested, model, hint)
        # Keep conflicting claims visible, even if they refer to the same directory.
        key = (selected.root, selected.report['code'])
        if selected.root is not None and key in seen:
            continue
        seen.add(key)
        candidates.append(selected)
    selected = next((candidate for candidate in candidates if candidate.report['code'] == 'ok'), None)
    if selected is None:
        selected = candidates[0] if candidates else _empty(None, requested, 'no_candidates')
    return selected, candidates, external_ignored


def doctor_chemkin_cli(options=None, *, model=None, bindings=None, environ=None, base=None,
                       config_origin='local'):
    """Report installation files and declared release without starting any process."""
    selected, candidates, ignored = _discover(options, model=model, bindings=bindings,
                                               environ=environ, base=base, config_origin=config_origin)
    return {**selected.report, 'backend': 'chemkin_cli', 'external_location_ignored': ignored,
            'license_status': 'unknown', 'environment_initialized': False,
            'candidates': [candidate.report for candidate in candidates]}

