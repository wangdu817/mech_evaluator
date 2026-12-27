"""Derived inlet properties for display, without modifying simulation inputs."""
from functools import lru_cache
from pathlib import Path
import re
import math
from .gas_io import load_gas


@lru_cache(maxsize=16)
def _atoms(path, phase, stamp, size):
    gas=load_gas(path,phase)
    return {s:{e:gas.n_atoms(s,e) if e in gas.element_names else 0.
               for e in ('C','H','O','S')} for s in gas.species_names}


def _composition_atoms(condition, mechanism=None):
    composition=condition.composition
    if not composition or any(not math.isfinite(x) or x<0 for x in composition.values()):
        raise ValueError('Invalid inlet mole fractions')
    if mechanism:
        path=Path(mechanism.path);stat=path.stat()
        atoms=_atoms(str(path),mechanism.phase,stat.st_mtime_ns,stat.st_size)
        aliases=mechanism.species_map
    else:
        atoms={};aliases={}
        # Only unambiguous molecular formulas when no mechanism is available.
        for species in composition:
            if species.upper() in {'AR','HE'}: atoms[species]={};continue
            tokens=re.findall(r'([CHONS])(\d*)',species)
            if ''.join(e+n for e,n in tokens)!=species:
                raise ValueError(f'Elemental composition unavailable: {species}')
            atom={}
            for element,count in tokens: atom[element]=atom.get(element,0)+int(count or 1)
            atoms[species]=atom
    return atoms, aliases


def inlet_equivalence_ratio(condition, mechanism=None):
    """Total-element oxygen required / available, including bound oxygen."""
    atoms, aliases = _composition_atoms(condition, mechanism)
    totals={e:0. for e in ('C','H','O','S')}
    composition = condition.composition
    for species,x in composition.items():
        if x==0: continue
        name=aliases.get(species,species)
        if name not in atoms: raise ValueError(f'Elemental composition unavailable: {species}')
        for element in totals: totals[element]+=x*atoms[name].get(element,0.)
    if totals['O']<=0: raise ValueError('No available oxygen; equivalence ratio undefined')
    return (2*totals['C']+.5*totals['H']+2*totals['S'])/totals['O']


def inlet_mixture_signature(condition, mechanism=None):
    """Describe fuel/blend identity without treating phi as the whole mixture."""
    atoms, aliases = _composition_atoms(condition, mechanism)
    canonical = {}
    for name, value in condition.composition.items():
        target = aliases.get(name, name)
        canonical[target] = canonical.get(target, 0.) + value
    fuel, diluent, other = {}, {}, {}
    oxygen = 0.
    for name, value in canonical.items():
        if not value:
            continue
        atom = atoms.get(name)
        if atom is None:
            raise ValueError(f'Elemental composition unavailable: {name}')
        demand = 2*atom.get('C', 0) + .5*atom.get('H', 0) + 2*atom.get('S', 0) - atom.get('O', 0)
        if demand > 1e-12:
            fuel[name] = value
        elif name.upper() == 'O2':
            oxygen += value
        elif name.upper() in {'N2', 'AR', 'HE', 'CO2', 'H2O'}:
            diluent[name.upper()] = value
        else:
            other[name] = value
    def blend(values):
        total = sum(values.values())
        return {name:value/total for name, value in sorted(values.items())} if total else {}
    return {'phi':inlet_equivalence_ratio(condition, mechanism), 'oxygen':oxygen,
            'fuel':sum(fuel.values()), 'fuel_blend':blend(fuel),
            'diluent_blend':blend(diluent), 'other':other}
