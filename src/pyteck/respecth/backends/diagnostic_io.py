"""Strict one-dimensional GetSolution CKCSV input and native SEN artifacts.

Format: Ansys v252 Visualization Manual section 3.2.5. Native coefficient
labels are supplied explicitly by a validated exporter, never guessed from
species names, ordering or the magnitude of a coefficient.
"""
from dataclasses import dataclass
from pathlib import Path
import csv
import json

import h5py
import numpy as np


class DiagnosticFormatError(ValueError):
    pass


@dataclass
class ArrayRow:
    name: str
    unit: str
    values: np.ndarray


@dataclass
class ArrayBlock:
    name: str
    count: int
    rows: list[ArrayRow]

    def row(self, name):
        selected = [r for r in self.rows if r.name == name]
        if len(selected) != 1:
            raise DiagnosticFormatError(f'Expected one native row {name!r}, found {len(selected)}')
        return selected[0]


def read_ckcsv(path, *, encoding='utf-8-sig'):
    """Read documented 1-D blocks; reject contours and truncated/unknown data."""
    blocks = []
    with Path(path).open(encoding=encoding, newline='') as stream:
        for line, raw in enumerate(csv.reader(stream), 1):
            cells = [v.strip() for v in raw]
            if not cells or not any(cells):
                continue
            # GetSolution commonly emits a terminating comma.
            while cells and not cells[-1]:
                cells.pop()
            if cells[0].lower() == 'label_2d':
                raise DiagnosticFormatError(f'Contour blocks are unsupported (line {line})')
            if cells[0].lower() == 'label':
                try:
                    if len(cells) != 3:
                        raise ValueError()
                    count = int(cells[2])
                    if count < 1 or not cells[1]:
                        raise ValueError()
                except ValueError as exc:
                    raise DiagnosticFormatError(f'Invalid block header at line {line}') from exc
                blocks.append(ArrayBlock(cells[1], count, []))
                continue
            if not blocks or len(cells) < 3:
                raise DiagnosticFormatError(f'Data outside a valid block at line {line}')
            block = blocks[-1]
            if len(cells) != block.count + 2:
                raise DiagnosticFormatError(f'Row length differs from block count at line {line}')
            try:
                values = np.asarray([float(v.replace('D', 'E').replace('d', 'e')) for v in cells[2:]])
            except ValueError as exc:
                raise DiagnosticFormatError(f'Invalid number at line {line}') from exc
            if not np.all(np.isfinite(values)):
                raise DiagnosticFormatError(f'Nonfinite values at line {line}')
            block.rows.append(ArrayRow(cells[0], cells[1], values))
    if not blocks or any(not b.rows for b in blocks):
        raise DiagnosticFormatError('No complete array blocks found')
    return blocks


def sensitivity_at_coordinate(block, *, coordinate_name, coordinate, baseline_name,
                              coefficient_rows, requested_indices, basis,
                              normalization='local', complete=False,
                              parameter_definition, zero_floor=1e-20):
    """Extract explicit native labels at an exact saved coordinate.

    Completeness comes from a verified export manifest, not inferred missing
    rows. Only local normalized coefficients are accepted in this adapter.
    """
    if normalization != 'local':
        raise DiagnosticFormatError('Only verified local normalization is supported')
    if not complete:
        raise DiagnosticFormatError('Native export completeness has not been verified')
    if basis not in {'temperature', 'X', 'Y', 'mass_flow_rate'}:
        raise DiagnosticFormatError('Unknown sensitivity variable basis')
    if not parameter_definition:
        raise DiagnosticFormatError('Native sensitivity parameter definition is required')
    if not np.isfinite(coordinate) or not np.isfinite(zero_floor) or zero_floor <= 0:
        raise DiagnosticFormatError('Invalid coordinate or zero floor')
    axis = block.row(coordinate_name).values
    if np.any(np.diff(axis) <= 0):
        raise DiagnosticFormatError('Native coordinate must be strictly increasing')
    matches = np.flatnonzero(np.isclose(axis, coordinate, rtol=1e-10, atol=1e-15))
    if len(matches) != 1:
        raise DiagnosticFormatError('Requested coordinate must match one native saved state')
    position = int(matches[0])
    indices = list(requested_indices)
    if not indices or len(set(indices)) != len(indices) or any(
            isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in indices):
        raise DiagnosticFormatError('Explicit unique nonnegative reaction indices are required')
    if any(i not in coefficient_rows for i in indices):
        raise DiagnosticFormatError('Requested reaction is missing from native SEN export')
    if len(set(coefficient_rows.values())) != len(coefficient_rows):
        raise DiagnosticFormatError('Multiple reactions map to the same native SEN label')
    baseline = float(block.row(baseline_name).values[position])
    coefficients = [float(block.row(coefficient_rows[i]).values[position]) for i in indices]
    # A locally normalized zero-baseline value cannot recover a raw derivative.
    usable = abs(baseline) > zero_floor
    return {'backend': 'chemkin', 'basis': basis, 'normalization': normalization,
            'parameter_definition': parameter_definition, 'coordinate': float(axis[position]),
            'coordinate_unit': block.row(coordinate_name).unit,
            'baseline': baseline, 'baseline_unit': block.row(baseline_name).unit,
            'reaction_indices': indices, 'native_labels': [coefficient_rows[i] for i in indices],
            'coefficient': coefficients if usable else [None] * len(indices),
            'derivative': [baseline*s for s in coefficients] if usable else [None] * len(indices),
            'complete': True, 'derivative_available': usable,
            'method': 'Chemkin native A-factor sensitivity; GetSolution export',
            'tolerance_verification': False}


def save_sensitivity(path, data, *, case_id, mechanism_sha256):
    """Atomically preserve precisely the available native variable, TEMP included."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + '.tmp')
    for key in ('coefficient', 'derivative'):
        if len(data[key]) != len(data['reaction_indices']):
            raise DiagnosticFormatError('Sensitivity array dimension mismatch')
    with h5py.File(temporary, 'w') as output:
        output.attrs.update(schema_version=1, case_id=case_id,
                            mechanism_sha256=mechanism_sha256, backend='chemkin', complete=True)
        output.attrs['metadata'] = json.dumps(data, allow_nan=False)
        output.create_dataset('reaction_indices', data=data['reaction_indices'])
        group = output.create_group(data['basis'])
        group.create_dataset('baseline', data=data['baseline'])
        if data['derivative_available']:
            group.create_dataset('coefficient', data=data['coefficient'])
            group.create_dataset('derivative', data=data['derivative'])
        group.attrs['available'] = bool(data['derivative_available'])
    temporary.replace(target)
    return str(target.resolve())
