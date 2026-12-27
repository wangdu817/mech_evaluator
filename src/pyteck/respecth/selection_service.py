"""XML selection, project scope persistence, and a pre-dispatch selection gate."""
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

import yaml

from .models import RunConfig, file_hash
from .ui_state import invalidate_precheck, precheck_signature, semantic_signature


def normalized_paths(paths, data_root):
    base = Path(data_root).expanduser().resolve()
    resolved = {}
    for value in paths:
        text = str(value).strip().strip('"')
        if text:
            path = (base / Path(text).expanduser()).resolve()
            resolved.setdefault(path, str(path))
    return list(resolved.values())


@dataclass(frozen=True)
class SelectedXML:
    path: str
    sources: tuple[str, ...]
    hidden: bool
    same_name: bool
    copies: tuple[str, ...]


@dataclass(frozen=True)
class ExperimentSelection:
    table: tuple[str, ...] = ()
    manual: tuple[str, ...] = ()

    @classmethod
    def from_sources(cls, table, manual, data_root):
        if isinstance(manual, str):
            manual = manual.splitlines()
        return cls(tuple(normalized_paths(table, data_root)),
                   tuple(normalized_paths(manual, data_root)))

    @property
    def paths(self):
        return tuple(dict.fromkeys((*self.table, *self.manual)))

    def with_visible(self, visible, chosen):
        visible = set(visible)
        chosen = dict.fromkeys(path for path in chosen if path in visible)
        selected = set(self.paths)
        table = (tuple(path for path in self.table if path not in visible or path in chosen)
                 + tuple(path for path in chosen if path not in selected))
        manual = tuple(path for path in self.manual if path not in visible or path in chosen)
        return ExperimentSelection(table, manual)

    def without(self, paths):
        paths = set(paths)
        return ExperimentSelection(tuple(path for path in self.table if path not in paths),
                                   tuple(path for path in self.manual if path not in paths))

    def inventory(self, visible, *, identify_copies=False):
        visible = set(visible)
        paths = self.paths
        names = Counter(Path(path).name.casefold() for path in paths)
        copies = defaultdict(list)
        hashes = {}
        if identify_copies:
            for path in paths:
                try:
                    hashes[path] = file_hash(path)
                except OSError:
                    continue
                copies[hashes[path]].append(path)
        table, manual = set(self.table), set(self.manual)
        return tuple(SelectedXML(
            path, tuple(source for source, members in (('table', table), ('manual', manual))
                        if path in members), path not in visible,
            names[Path(path).name.casefold()] > 1,
            tuple(other for other in copies.get(hashes.get(path), ()) if other != path)
        ) for path in paths)


class SelectionPlan(NamedTuple):
    plan_id: str
    case_ids: tuple[str, ...]
    eligible_case_ids: tuple[str, ...]


def _scope(config, selection, mechanism_ids, root):
    library = deepcopy(config)
    selection = ExperimentSelection.from_sources(selection.table, selection.manual, root)
    if library.get('schema_version', 1) != 1 or 'selector' in library:
        raise ValueError('T01 requires a v1 input library and a separate project selector')
    library['datasets'] = normalized_paths(
        [*library.get('datasets', []), *selection.paths], root)
    library.setdefault('mechanisms', [])
    for entry in library['mechanisms']:
        for key in ('path', 'thermo', 'transport'):
            if entry.get(key):
                entry[key] = normalized_paths([entry[key]], root)[0]
    ids = [entry['id'] for entry in library['mechanisms']]
    if len(ids) != len(set(ids)):
        raise ValueError('Mechanism IDs must be unique')
    chosen = set(mechanism_ids)
    if unknown := chosen.difference(ids):
        raise ValueError(f'Unknown selected mechanism IDs: {sorted(unknown)}')
    return {'config': library, 'selector': {
        'table': sorted(selection.table), 'manual': sorted(selection.manual),
        'mechanism_ids': sorted(chosen)}}


def _effective_config(scope):
    config = deepcopy(scope['config'])
    selector = scope['selector']
    selected = set(selector['mechanism_ids'])
    config['mechanisms'] = sorted(
        (entry for entry in config['mechanisms'] if entry['id'] in selected),
        key=lambda entry: entry['id'])
    config['datasets'] = sorted(set(selector['table']) | set(selector['manual']))
    return config


def _scope_signature(scope, root, *, hash_inputs=True):
    return semantic_signature({
        'selection': scope['selector'],
        'mechanism_library': sorted(scope['config']['mechanisms'], key=lambda entry: entry['id']),
        'effective': precheck_signature(_effective_config(scope), root=root, _hash_inputs=hash_inputs),
    })


def mark_selection_pending(state, message):
    """Block execution for an invalid edit that cannot be registered as a scope."""
    invalidate_precheck(state)
    state['selection_edit_error'] = str(message)


def edit_selection(state, config, selection, mechanism_ids, *, root):
    """Register the current draft before any precheck, export or dispatch."""
    try:
        scope = _scope(config, selection, mechanism_ids, root)
        previous = state.get('selection_editing')
        if previous is None or not _same_scope(previous, scope, root):
            invalidate_precheck(state)
        elif ((checked := state.get('selection_prechecked'))
              and checked['signature'] != _scope_signature(scope, root)):
            invalidate_precheck(state)
    except (OSError, AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        mark_selection_pending(state, error)
        raise
    state['selection_editing'] = scope
    state.pop('selection_edit_error', None)


def _same_scope(left, right, root):
    return _scope_signature(left, root, hash_inputs=False) == _scope_signature(
        right, root, hash_inputs=False)


def apply_selection(state, *, root):
    """Apply the draft, including an explicitly empty XML or mechanism selection."""
    if 'selection_edit_error' in state:
        raise ValueError(state['selection_edit_error'])
    if 'selection_editing' not in state:
        raise ValueError('No selection draft to apply')
    if not selection_is_applied(state, root=root):
        invalidate_precheck(state)
    state['selection_applied'] = deepcopy(state['selection_editing'])


def selection_is_applied(state, *, root):
    editing = state.get('selection_editing')
    applied = state.get('selection_applied')
    return bool(editing and applied and 'selection_edit_error' not in state
                and _same_scope(editing, applied, root))


def project_selection_state(state):
    """Return the JSON-compatible project draft with its full library and selection."""
    payload = {'selection_schema_version': 1, 'editing': deepcopy(state['selection_editing']),
               'applied': deepcopy(state.get('selection_applied'))}
    if 'selection_edit_error' in state:
        payload['edit_error'] = state['selection_edit_error']
    return payload


def restore_project_selection(state, payload, *, root):
    """Restore both project scopes after the caller resolves portable path tokens."""
    if payload.get('selection_schema_version') != 1:
        raise ValueError('Unsupported or missing project selection schema')
    scopes = {}
    for name in ('editing', 'applied'):
        scope = payload[name]
        if name == 'applied' and scope is None:
            continue
        selector = scope['selector']
        for key in ('table', 'manual', 'mechanism_ids'):
            values = selector[key]
            if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
                raise ValueError(f'Invalid project selector: {key}')
        selection = ExperimentSelection.from_sources(selector['table'], selector['manual'], root)
        library = scope['config']
        if set(selection.paths).difference(normalized_paths(library['datasets'], root)):
            raise ValueError('Project selector references XML outside its library')
        scopes[f'selection_{name}'] = _scope(library, selection, selector['mechanism_ids'], root)
    error = payload.get('edit_error')
    if error is not None and not isinstance(error, str):
        raise ValueError('Invalid project selection edit error')
    invalidate_precheck(state)
    state.pop('selection_applied', None)
    state.pop('selection_edit_error', None)
    state.update(scopes)
    if error is not None:
        state['selection_edit_error'] = error


def import_v1_selection(state, config, *, root):
    """Import an explicit v1 runnable config, where listed inputs define its scope."""
    selection = ExperimentSelection.from_sources(config['datasets'], (), root)
    edit_selection(state, config, selection, [entry['id'] for entry in config['mechanisms']],
                   root=root)
    apply_selection(state, root=root)


def runnable_config(state, *, root):
    """Resolve and validate the effective applied v1 input scope."""
    if not selection_is_applied(state, root=root):
        invalidate_precheck(state)
        raise ValueError('Apply selection edits before checking, exporting or running')
    config = _effective_config(state['selection_applied'])
    if not config['datasets'] or not config['mechanisms']:
        raise ValueError('Select at least one dataset and mechanism')
    for entry in config['mechanisms']:
        if not entry.get('path'):
            raise ValueError(f"Selected mechanism has no source: {entry['id']}")
    files = list(config['datasets'])
    for entry in config['mechanisms']:
        files.extend(entry[key] for key in ('path', 'thermo', 'transport') if entry.get(key))
    for path in files:
        if not Path(path).is_file():
            invalidate_precheck(state)
            raise ValueError(f'Selected input is missing: {path}')
    if overrides := config.get('dataset_configs'):
        from .reader import load_experiment
        keys = set(config['datasets']) | {Path(path).name for path in config['datasets']}
        # Legacy per-XML overrides also accept the reader's experiment ID.
        if overrides.keys() - keys:
            keys.update(load_experiment(path).id for path in config['datasets'])
        config['dataset_configs'] = {key: value for key, value in overrides.items() if key in keys}
    return RunConfig.from_dict(config, Path(root))


def export_runnable_yaml(state, *, root):
    """Export the applied effective scope as a standalone v1 run configuration."""
    return yaml.safe_dump(runnable_config(state, root=root).to_dict(), allow_unicode=True, sort_keys=False)


def precheck_selection(state, *, root, output, progress=None):
    """Build the selected cases in a caller-owned preparation directory."""
    from .cases import ensure_unique_case_ids
    from .runner import prepare_run

    invalidate_precheck(state)
    config = runnable_config(state, root=root)
    signature = _scope_signature(state['selection_applied'], root)
    config.output = str((Path(root) / output).resolve())
    experiments, cases, notes = prepare_run(config, progress=progress)
    ensure_unique_case_ids(cases)
    if (not selection_is_applied(state, root=root)
            or _scope_signature(state['selection_applied'], root) != signature):
        invalidate_precheck(state)
        raise ValueError('Selection changed during precheck')
    case_ids = tuple(case.id for case in cases)
    eligible = tuple(case.id for case in cases if not case.issues)
    plan = SelectionPlan(semantic_signature({'signature': signature, 'cases': case_ids,
                                            'precheck': uuid4().hex}), case_ids, eligible)
    state['selection_prechecked'] = {'signature': signature, 'plan': plan}
    return plan, experiments, cases, notes


def selection_precheck_valid(state, *, root):
    checked = state.get('selection_prechecked')
    valid = bool(checked and selection_is_applied(state, root=root)
                 and checked['signature'] == _scope_signature(state['selection_applied'], root))
    if not valid:
        invalidate_precheck(state)
    return valid


def confirm_selection(state, plan_id, *, root):
    if (not selection_precheck_valid(state, root=root)
            or state['selection_prechecked']['plan'].plan_id != plan_id):
        raise ValueError('Selection precheck is stale')
    state['selection_confirmed'] = plan_id


def allowed_case_ids(state, plan_id, *, root):
    """Return IDs from the current confirmed plan, or an empty tuple for stale work."""
    if selection_precheck_valid(state, root=root) and state.get('selection_confirmed') == plan_id:
        plan = state['selection_prechecked']['plan']
        if plan.plan_id == plan_id:
            return plan.eligible_case_ids
    return ()



def validate_dispatch_case_ids(state, plan_id, case_ids, *, root):
    """Reject any proposed submission outside the confirmed eligible case IDs."""
    proposed = tuple(case_ids)
    allowed = set(allowed_case_ids(state, plan_id, root=root))
    counts = Counter(proposed)
    duplicates = sorted(identity for identity, count in counts.items() if count > 1)
    outside = sorted(counts.keys() - allowed)
    if outside or duplicates:
        raise ValueError(f'Dispatch rejected: outside confirmed scope={outside}; duplicates={duplicates}')
    return proposed
