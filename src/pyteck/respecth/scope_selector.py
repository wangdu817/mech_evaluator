"""Explicit row identities and selection state for headless clients."""
from dataclasses import dataclass
from pathlib import Path
import re

from .models import digest
from .reader import resolve_condition


class SelectorMismatch(ValueError):
    """A selector can no longer be resolved against its input library."""

    def __init__(self, message, **details):
        super().__init__(message)
        self.details = details


@dataclass(frozen=True, order=True)
class RowRef:
    input_id: str
    sha256: str
    group_id: str
    point_index: int


@dataclass(frozen=True)
class ScopeNode:
    kind: str
    id: str
    label: str
    children: tuple = ()
    row: RowRef | None = None
    property_ids: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()
    scan_name: str | None = None
    coordinate_si: float | None = None
    fixed_si: tuple = ()

    def rows(self):
        if self.row is not None:
            return frozenset((self.row,))
        return frozenset(row for child in self.children for row in child.rows())

    def state(self, selected):
        rows = self.rows()
        checked = rows.intersection(selected)
        if not checked:
            return "unchecked"
        return "checked" if checked == rows else "mixed"

    def toggle(self, selected, checked):
        rows = self.rows()
        return frozenset(selected).union(rows) if checked else frozenset(selected).difference(rows)


def row_ref(experiment, group_id, index):
    return RowRef(experiment.id, experiment.sha256, group_id, index)


def fixed_conditions(condition):
    """Fixed SI fields, excluding the scan axis and presentation metadata."""
    fields = {"temperature": condition.temperature, "pressure": condition.pressure,
              "residence time": condition.residence_time, "volume": condition.volume,
              "composition": tuple(sorted(condition.composition.items()))}
    fields.pop(condition.scan_name, None)
    return tuple(fields.items())


def fixed_condition_id(condition):
    return digest({"scan": condition.scan_name, "fixed": fixed_conditions(condition)})


def build_tree(experiment, settings=None):
    """Keep raw group/row identities even when views reorder or filter nodes."""
    groups = []
    properties = {}
    for series in experiment.observations:
        group_properties = properties.setdefault(series.group_id, {})
        for index in series.point_indices:
            group_properties.setdefault(index, []).append(series.property_id)
    for group in experiment.groups:
        subgroups = {}
        for index, condition in enumerate(group.conditions):
            resolved = resolve_condition(condition, settings or {})
            row = row_ref(experiment, group.id, index)
            subgroups.setdefault(fixed_condition_id(resolved), []).append(
                ScopeNode("row", digest((experiment.id, group.id, index)), str(index), row=row,
                          property_ids=tuple(properties.get(group.id, {}).get(index, ())),
                          issues=tuple(resolved.issues), scan_name=resolved.scan_name,
                          coordinate_si=resolved.scan_value, fixed_si=fixed_conditions(resolved)))
        groups.append(ScopeNode("dataGroup", digest((experiment.id, group.id)), group.label or group.id,
                                tuple(ScopeNode("physical", digest((experiment.id, group.id, key)),
                                                group.scan_name, tuple(rows), scan_name=group.scan_name,
                                                fixed_si=rows[0].fixed_si)
                                      for key, rows in subgroups.items())))
    return ScopeNode("xml", experiment.id, Path(experiment.path).name, tuple(groups))


def selector_from_rows(experiments, selected, mechanism_ids):
    """Encode a selection using logical rows, independently of tree presentation."""
    selected = set(selected)
    entries = []
    for experiment in experiments:
        groups = {}
        for group in experiment.groups:
            for i in range(len(group.points)):
                row = row_ref(experiment, group.id, i)
                if row in selected:
                    groups.setdefault(group.id, []).append(i)
                    selected.remove(row)
        if groups:
            entries.append({"path": experiment.path, "sha256": experiment.sha256, "groups": groups})
    if selected:
        raise SelectorMismatch("Selected rows are missing from the experiment library",
                               missing=[vars(row).copy() for row in sorted(selected)])
    return {"datasets": entries, "mechanisms": list(mechanism_ids)}


def normalize_selector(selector, resolve):
    if not isinstance(selector, dict) or set(selector) != {"datasets", "mechanisms"}:
        raise ValueError("v2 selector requires explicit datasets and mechanisms arrays")
    entries, ids = selector["datasets"], selector["mechanisms"]
    if (not isinstance(entries, list) or not isinstance(ids, list)
            or any(not isinstance(item, str) or not item for item in ids)
            or len(ids) != len(set(ids))):
        raise ValueError("Invalid selector datasets or mechanism IDs")
    paths = set()
    result = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256", "groups"}:
            raise ValueError("selector dataset requires path, sha256 and groups")
        path, checksum, groups = entry["path"], entry["sha256"], entry["groups"]
        if (not isinstance(path, str) or not path or not isinstance(checksum, str)
                or not re.fullmatch("[0-9a-fA-F]{64}", checksum) or not isinstance(groups, dict)):
            raise ValueError("Invalid selector path, SHA-256 or groups")
        path = resolve(path)
        if path in paths:
            raise ValueError(f"Duplicate selector dataset: {path}")
        paths.add(path)
        normalized = {}
        for group, indices in groups.items():
            if (not isinstance(group, str) or not isinstance(indices, list)
                    or any(type(index) is not int or index < 0 for index in indices)
                    or len(indices) != len(set(indices))):
                raise ValueError(f"Invalid selector row indices for {group!r}")
            normalized[group] = sorted(indices)
        result.append({"path": path, "sha256": checksum.lower(), "groups": normalized})
    return {"datasets": sorted(result, key=lambda item: item["path"]), "mechanisms": sorted(ids)}


def resolve_rows(experiment, selection):
    """Resolve against the exact frozen XML, including explicitly empty selections."""
    if selection is not None and experiment.sha256 != selection["sha256"]:
        raise SelectorMismatch(f"Selector SHA-256 differs for {experiment.path}", path=experiment.path,
                               expected=selection["sha256"], actual=experiment.sha256)
    groups = {group.id: group for group in experiment.groups}
    if len(groups) != len(experiment.groups):
        raise SelectorMismatch(f"Ambiguous dataGroup IDs in {experiment.path}", path=experiment.path)
    if selection is None:
        return {key: frozenset(range(len(group.points))) for key, group in groups.items()}
    rows = {}
    for key, indices in selection["groups"].items():
        if key not in groups:
            raise SelectorMismatch(f"Selector dataGroup {key!r} missing from {experiment.path}",
                                   path=experiment.path, group_id=key)
        missing = [index for index in indices if index >= len(groups[key].points)]
        if missing:
            raise SelectorMismatch(f"Selector rows {missing} missing from {experiment.path}, group {key!r}",
                                   path=experiment.path, group_id=key, point_indices=missing)
        rows[key] = frozenset(indices)
    return rows

