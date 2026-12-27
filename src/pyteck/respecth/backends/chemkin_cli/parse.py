"""Strict v252 closed-batch CKCSV mapping for complete engineering results."""
import math

import numpy as np

from ..diagnostic_io import DiagnosticFormatError, read_ckcsv
from ...solvers import NoIgnition, extract_ignition
from .process import ProtocolError


_DIMENSIONLESS = {'': 1., '1': 1., '-': 1., 'none': 1., 'mole fraction': 1., 'mass fraction': 1.}
_BASE_ROWS = {
    'time': ('Time', {'s': 1., 'sec': 1., 'ms': 1e-3}),
    'temperature': ('Temperature', {'k': 1.}),
    'pressure': ('Pressure', {'pa': 1., 'kpa': 1000., 'bar': 100000., 'atm': 101325.}),
    'volume': ('Volume', {'m3': 1., 'cm3': 1e-6}),
}
_SPECIES_ROWS = {
    'mole_fractions': ('Mole_fraction_', _DIMENSIONLESS),
    'mass_fractions': ('Mass_fraction_', _DIMENSIONLESS),
    'concentrations': ('Concentration_', {'mol/m3': 1., 'mole/m3': 1.,
                                            'mol/cm3': 1e6, 'mole/cm3': 1e6, 'kmol/m3': 1e3}),
}


def _single_block(path):
    blocks = read_ckcsv(path)
    if len(blocks) != 1 or blocks[0].name != 'solution_no_1':
        raise DiagnosticFormatError('Expected exactly solution_no_1')
    block = blocks[0]
    if len({r.name.casefold() for r in block.rows}) != len(block.rows):
        raise DiagnosticFormatError('Duplicate row label')
    return block


def parse_solution(path, mass_path, case, parameters, composition):
    try:
        block = _single_block(path)
        mass = _single_block(mass_path)
        if len(set(case.mechanism.species)) != len(case.mechanism.species) or not case.mechanism.species:
            raise DiagnosticFormatError('Missing or duplicate species')
        names = set(case.mechanism.species)
        mapping = {}

        def read(label, units, source=block):
            row = source.row(label)
            unit = row.unit.strip().casefold().replace('^', '')
            if unit not in units:
                raise ProtocolError('unit_unknown', 'parse', label)
            scale = units[unit]
            mapping[('mass:' if source is mass else '') + label] = {'unit': row.unit, 'scale_to_si': scale}
            return row.values * scale

        history = {field: read(label, units) for field, (label, units) in _BASE_ROWS.items()}
        for field, (prefix, units) in _SPECIES_ROWS.items():
            source = mass if field == 'mass_fractions' else block
            exported = {r.name[len(prefix):] for r in source.rows if r.name.startswith(prefix)}
            if not exported and field == 'concentrations':
                continue
            if exported != names:
                raise DiagnosticFormatError('Unexpected or missing species rows')
            history[field] = np.column_stack([read(prefix + name, units, source) for name in case.mechanism.species])
        for field, (label, units) in _BASE_ROWS.items():
            if mass.count != block.count or not np.allclose(read(label, units, mass), history[field],
                                                            rtol=1e-9, atol=1e-15):
                raise DiagnosticFormatError('GetSolution state exports are misaligned')
        times = history['time']
        end = parameters['end_time_s']
        interval = parameters['sample_interval_s']
        if (len(times) < 2 or times[0] != 0. or not np.all(np.diff(times) > 0)
                or not math.isclose(times[-1], end, rel_tol=1e-8, abs_tol=1e-15)
                or np.max(np.diff(times)) > interval * (1 + 1e-6)):
            raise DiagnosticFormatError('Incomplete or undersampled time domain')
        if any(not np.all(np.isfinite(values)) for values in history.values()):
            raise DiagnosticFormatError('Nonfinite SI values')
        for field in ('temperature', 'pressure', 'volume'):
            if np.any(history[field] <= 0):
                raise DiagnosticFormatError('Nonpositive thermodynamic state')
        for field in ('mole_fractions', 'mass_fractions'):
            fractions = history[field]
            if (np.any(fractions < 0.) or np.any(fractions > 1.)
                    or not np.allclose(fractions.sum(axis=1), 1., rtol=0., atol=1e-6)):
                raise DiagnosticFormatError('Invalid composition')
        if (not np.allclose(history['volume'], parameters['volume_m3'], rtol=1e-6, atol=0.)
                or not math.isclose(history['temperature'][0], parameters['temperature_K'], rel_tol=1e-6)
                or not math.isclose(history['pressure'][0], parameters['pressure_Pa'], rel_tol=1e-6)):
            raise DiagnosticFormatError('Initial state or constant-volume history differs from input')
        initial = np.array([composition.get(name, 0.) for name in case.mechanism.species])
        if not np.allclose(history['mole_fractions'][0], initial / initial.sum(), rtol=1e-6, atol=1e-8):
            raise DiagnosticFormatError('Initial mixture differs from input')
        concentrations = (history['pressure'] / (8.31446261815324 * history['temperature']))[:, None]
        expected_concentrations = concentrations * history['mole_fractions']
        if 'concentrations' in history:
            if (np.any(history['concentrations'] < 0.) or not np.allclose(
                    history['concentrations'], expected_concentrations, rtol=5e-5, atol=1e-8)):
                raise DiagnosticFormatError('Concentrations disagree with the exported ideal-gas state')
        else:
            history['concentrations'] = expected_concentrations
            mapping['concentrations'] = {'source': 'X * P / (R * T)', 'unit': 'mol/m3'}
    except (DiagnosticFormatError, OSError, UnicodeError, KeyError) as exc:
        raise ProtocolError('output_incomplete', 'parse', 'invalid CKCSV or state coverage') from exc

    predictions = {}
    solver = {'endpoint': float(times[-1]), 'unit_mapping': mapping, 'sample_count': len(times),
              'maximum_sample_gap_seconds': float(np.max(np.diff(times)))}
    try:
        if case.kind == 'ignition':
            definition = case.config['ignition_type']
            signal = definition['target']
            if signal in {'p', 'P', 'pressure'}:
                values = history['pressure']
            elif signal in {'T', 'temperature'}:
                values = history['temperature']
            else:
                name = case.mechanism.species_map.get(signal, signal)
                values = history['mass_fractions'][:, case.mechanism.species.index(name)]
            delay = extract_ignition(times, values, definition['type'], case.config)
            solver['ignition_definition_used'] = definition
            for target in case.targets:
                if target['quantity'] != 'ignition delay':
                    raise ValueError()
                predictions[target['key']] = delay
        else:
            for target in case.targets:
                coordinate = float(target.get('coordinate', case.condition.scan_value))
                name = case.mechanism.species_map.get(target['species'], target['species'])
                unit = target['units']
                if unit not in {'mol/m3', 'mol/cm3', 'mole fraction', 'dimensionless', '1', 'ppm', 'ppb', '%', 'percent', 'fraction'}:
                    raise ProtocolError('unit_unknown', 'parse', 'profile observation')
                field = 'concentrations' if unit in {'mol/m3', 'mol/cm3'} else 'mole_fractions'
                index = case.mechanism.species.index(name)
                if not math.isfinite(coordinate) or coordinate < times[0] or coordinate > times[-1]:
                    raise ValueError()
                predictions[target['key']] = float(np.interp(coordinate, times, history[field][:, index]))
            solver.update(profile_model='adiabatic_constant_volume', shared_profile=True)
        if not predictions or len(predictions) != len(case.targets):
            raise ValueError()
    except NoIgnition as exc:
        raise ProtocolError('no_ignition', 'parse') from exc
    except (ValueError, KeyError) as exc:
        if isinstance(exc, ProtocolError):
            raise
        raise ProtocolError('output_incomplete', 'parse', 'incomplete or invalid observation targets') from exc
    return history, predictions, solver

