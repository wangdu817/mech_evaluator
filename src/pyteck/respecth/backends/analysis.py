"""Chemkin diagnostic orchestration; never load the native library here."""
from dataclasses import asdict
from pathlib import Path
import math

from ..models import file_hash
from .process import run_native


CHEMKIN_CLI_ANALYSIS_CAPABILITIES = {
    name: {'supported': False, 'reason': 'Chemkin CLI has no qualified diagnostic export in T13'}
    for name in ('rop', 'sensitivity')
}


def _require_native_analysis(case):
    if case.config.get('backend') == 'chemkin_cli':
        raise ValueError(CHEMKIN_CLI_ANALYSIS_CAPABILITIES['sensitivity']['reason'])


def validate_native_inputs(case):
    inputs = case.mechanism.provenance.get('backend_inputs', {}).get('chemkin', {})
    if not inputs.get('chem') or not inputs.get('therm'):
        raise ValueError('Frozen Chemkin chemistry/thermodynamic inputs are required')
    for name in ('chem', 'therm', 'tran'):
        item = inputs.get(name)
        if item and (not isinstance(item, dict) or not item.get('sha256')
                     or not Path(item.get('path', '')).is_file()
                     or file_hash(item['path']) != item['sha256']):
            raise ValueError('Frozen Chemkin input missing or changed: ' + name)
    return inputs


def _execute(case, result, indices, directory, *, target_key=None, reference_time=None,
             floor=1e-20, cancel_file=None, progress=None):
    _require_native_analysis(case)
    from ..analysis import history_coordinates
    history_coordinates(case, result)
    validate_native_inputs(case)
    from ..native_analysis import guard
    guard(cancel_file)
    if not math.isfinite(floor) or floor <= 0:
        raise ValueError('Use a positive finite zero floor')
    count = case.mechanism.provenance['backend_inputs']['chemkin'].get('n_reactions')
    indices = list(dict.fromkeys(indices))
    if not indices or count is None or any(isinstance(i, bool) or not isinstance(i, int)
                                          or not 0 <= i < count for i in indices):
        raise ValueError('Select valid explicit reaction indices')
    options = case.config.get('chemkin', {})
    destination = Path(directory or Path(result.history_path).parent/'analysis-native')
    if progress:
        progress(0, 1, 'Chemkin native sensitivity equations and result extraction')
    data = run_native('sensitivity', {'case': asdict(case), 'result': asdict(result),
                      'reaction_indices': indices, 'target_key': target_key,
                      'reference_time': reference_time, 'zero_floor': floor},
                      options, destination, options.get('timeout_seconds', 1800), cancel_file)
    if progress:
        progress(1, 1, 'Chemkin native sensitivity complete')
    return data


def compute_sensitivity(case, result, target_key, indices, directory, **kwargs):
    _require_native_analysis(case)
    if case.kind == 'ignition':
        raise ValueError('Ignition sensitivity supports fixed-time temperature only')
    return _execute(case, result, indices, directory, target_key=target_key, **kwargs)


def compute_temperature_sensitivity(case, result, indices, reference_time, *, directory=None,
                                    cancel_file=None, progress=None):
    _require_native_analysis(case)
    if case.kind != 'ignition' or not math.isfinite(reference_time) or reference_time <= 0:
        raise ValueError('Temperature sensitivity requires ignition at a positive fixed time')
    return _execute(case, result, indices, directory, target_key='temperature_at_fixed_time',
                    reference_time=reference_time, cancel_file=cancel_file, progress=progress)
