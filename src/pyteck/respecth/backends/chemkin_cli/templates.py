"""Version-specific, structured preview of a homogeneous gas batch reactor."""

from collections.abc import Mapping
from hashlib import sha256
import math
import re


REFERENCE = 'https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/chemkin_in/i236573630052545270255.html'
_TEMPLATE = 'CONV\nENRG\n{fields}\n{composition}\nEND\n'
_FIELDS = (
    ('TEMP', 'temperature_K', 'K', 'K', 1.0),
    ('PRES', 'pressure_Pa', 'Pa', 'atm', 1.0 / 101325.0),
    ('VOL', 'volume_m3', 'm^3', 'cm^3', 1e6),
    ('TIME', 'end_time_s', 's', 's', 1.0),
    ('DTSV', 'sample_interval_s', 's', 's', 1.0),
    ('ATOL', 'atol', '1', '1', 1.0),
    ('RTOL', 'rtol', '1', '1', 1.0),
)
_SPECIES = re.compile(r'[A-Za-z0-9][A-Za-z0-9_()+*.#-]{0,31}')
_FORMAT = '.17g'
_TEMPLATE_HASH = sha256(repr(('252', _TEMPLATE, _FIELDS, 'REAC', _FORMAT)).encode('ascii')).hexdigest()


class InvalidPreview(ValueError):
    """An input error with a safe, fixed reason and no source-path details."""


def species_token(value):
    return isinstance(value, str) and _SPECIES.fullmatch(value) is not None


def check_parameters(parameters):
    if not isinstance(parameters, Mapping):
        raise InvalidPreview('parameters_must_be_mapping')
    required = {field for _, field, *_ in _FIELDS} | {'mole_fractions'}
    if parameters.keys() - required:
        raise InvalidPreview('unknown_parameter')
    if required - parameters.keys():
        # Only names from the adapter's schema can appear here.
        raise InvalidPreview('missing_parameters: ' + ', '.join(sorted(required - parameters.keys())))


def _number(value, field, low=0, upper=None):
    try:
        number = float(value) if type(value) in (float, int) else math.nan
    except OverflowError:
        number = math.inf
    if not math.isfinite(number) or number < low or (upper is not None and number > upper):
        raise InvalidPreview(f'invalid_number: {field}')
    return number


def render_closed_batch(parameters, species, species_map):
    fields = {}
    if not isinstance(species_map, Mapping) or any(
        not species_token(source) or not species_token(target) for source, target in species_map.items()
    ):
        raise InvalidPreview('invalid_species_map')
    for keyword, name, si_unit, written_unit, factor in _FIELDS:
        si_value = _number(parameters[name], name)
        written = si_value * factor
        if not math.isfinite(written) or written <= 0:
            raise InvalidPreview(f'invalid_number: {name}')
        fields[keyword] = {'si_value': si_value, 'si_unit': si_unit,
                           'written_value': written, 'written_unit': written_unit}
    if parameters['sample_interval_s'] > parameters['end_time_s']:
        raise InvalidPreview('sample_interval_exceeds_end_time')

    fractions = parameters['mole_fractions']
    if not isinstance(fractions, Mapping) or not fractions:
        raise InvalidPreview('missing_composition')
    applied = {}
    si_fractions = {}
    for name, fraction in fractions.items():
        if not species_token(name):
            raise InvalidPreview('invalid_species_name')
        target = species.get(species_map.get(name, name).casefold())
        if target is None or not species_token(target):
            raise InvalidPreview('species_not_in_native_input')
        number = _number(fraction, 'mole_fractions', upper=1.0)
        applied.setdefault(target, []).append(number)
        si_fractions[name] = number
    total = math.fsum(si_fractions.values())
    if not math.isclose(total, 1.0, rel_tol=0, abs_tol=1e-12):
        raise InvalidPreview('mole_fractions_must_sum_to_one')
    composition = {name: math.fsum(applied[name]) / total for name in sorted(applied)}
    lines = [f'{key} {format(value["written_value"], _FORMAT)}' for key, value in fields.items()]
    composition_lines = [f'REAC {name} {format(value, _FORMAT)}' for name, value in composition.items()]
    text = _TEMPLATE.format(fields='\n'.join(lines), composition='\n'.join(composition_lines))
    fields['REAC'] = {'si_value': si_fractions, 'si_unit': '1',
                      'written_value': composition, 'written_unit': '1'}
    return {'text': text, 'fields': fields, 'template_sha256': _TEMPLATE_HASH, 'template_reference': REFERENCE}

