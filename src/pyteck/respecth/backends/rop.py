"""Gas ROP from Chemkin native forward/reverse rates, never Cantera rates."""
from dataclasses import asdict
from pathlib import Path
import json
import tempfile
import ctypes
import copy

import h5py
import numpy as np


def reaction_mapping(native_equations, equations, native_parameters=None, common_parameters=None):
    """Reject ambiguous duplicate equations rather than guessing native indices."""
    from .native_diagnostics import equation_key as key
    native, common = list(map(key, native_equations)), list(map(key, equations))
    if len(native) != len(common) or set(native) != set(common):
        raise ValueError('Chemkin reaction equations differ from frozen mechanism')
    result=[]
    for i,k in enumerate(common):
        candidates=[j for j,n in enumerate(native) if n==k]
        if len(candidates)>1:
            if native_parameters is None or common_parameters is None or common_parameters[i] is None:
                raise ValueError('Duplicate reaction equations require a verified occurrence mapping')
            candidates=[j for j in candidates if np.allclose(native_parameters[j],common_parameters[i],rtol=1e-5,atol=1e-10)]
        if len(candidates)!=1 or candidates[0] in result:
            raise ValueError('Duplicate reaction parameters are ambiguous or do not match')
        result.append(candidates[0])
    return result


def contributions(reactants, products, forward, reverse, species_source):
    """Return SI gross creation/destruction and enforce native source balance."""
    values = [np.asarray(v, dtype=float) for v in (reactants, products, forward, reverse)]
    reactants, products, forward, reverse = values
    if any(v.shape != forward.shape for v in values) or not all(np.all(np.isfinite(v)) for v in values):
        raise ValueError('Invalid native reaction rate dimensions or values')
    if any(np.any(v < 0) for v in values) or not np.isfinite(species_source):
        raise ValueError('Invalid negative reaction rate or nonfinite native source')
    formation = (products*forward + reactants*reverse)*1e6
    destruction = (reactants*forward + products*reverse)*1e6
    net = (products-reactants)*(forward-reverse)*1e6
    error = abs(float(sum(net))-float(species_source)*1e6)
    if error > max(float(sum(formation+destruction))*1e-8, 1e-20):
        raise ValueError(f'Chemkin reaction sum does not reproduce native species source: sum={float(sum(net)):g}, source={float(species_source)*1e6:g}, error={error:g}')
    return formation, destruction, net, error


def compute_rop(case, result, species, row, top_n=15, profile_points=200, cancel_file=None, *, _refinement=0, rop_mode=None):
    from .process import run_native, NativeExecutionError
    from ..runner import project_root
    from ..solvers import Cancelled, simulate_case
    base = project_root()/'.cache/analysis-trajectories'
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='chemkin-rop-', dir=base) as directory:
        try:
            response = run_native('rop', {'case': asdict(case), 'result': asdict(result),
                'species': species, 'row': row, 'rop_mode': rop_mode, 'top_n': top_n, 'profile_points': profile_points},
                case.config.get('chemkin', {}), directory,
                case.config.get('chemkin', {}).get('timeout_seconds', 1800), cancel_file)
        except NativeExecutionError as exc:
            if case.kind != 'pfr' or _refinement >= 2 or 'quadrature unverified' not in str(exc):
                raise
            local=copy.deepcopy(case)
            with h5py.File(result.history_path,'r') as store:
                intervals=max(len(store['time'])-1,case.config.get('history_min_intervals',100))*10
            local.config.update(history_min_intervals=intervals,verify=True)
            rebuilt=simulate_case(local,Path(directory)/'refined',cancel_file)
            if rebuilt.status == 'cancelled': raise Cancelled(rebuilt.reason)
            if rebuilt.status != 'success': raise ValueError('Chemkin ROP refinement failed: '+rebuilt.reason)
            for key,value in result.predictions.items():
                actual=rebuilt.predictions.get(key)
                if actual is None or not np.isfinite(actual) or abs(actual-value)>max(abs(value)*case.config.get('validation_relative',.01),case.config.get('validation_absolute',1e-10)):
                    raise ValueError('Chemkin ROP refinement changed cached outlet observable')
            with h5py.File(rebuilt.history_path,'r') as store:
                final_row=len(store['time'])-1
            response=compute_rop(local,rebuilt,species,final_row,top_n,profile_points,cancel_file,_refinement=_refinement+1,rop_mode=rop_mode)
            response['quadrature'].setdefault('refinement',[]).insert(0,{'refined_intervals':intervals})
            response['quadrature']['original_history_unchanged']=True
        response.pop('_execution', None)
        if response.get('status') == 'cancelled':
            raise Cancelled(response.get('reason', 'Cancelled'))
        return response


def native_rop(payload, directory):
    """Run only inside the disposable native process; stream history states."""
    from .native import _load, _chemistry, _working, species_order
    from ..models import case_from_dict, file_hash
    from ..gas_io import load_gas
    case = case_from_dict(payload['case'])
    result = payload['result']
    if result['case_id'] != case.id or result['status'] != 'success' or not result.get('validation', {}).get('passed'):
        raise ValueError('ROP requires matching verified successful result')
    species = payload['species']
    mapped = case.mechanism.species_map.get(species, species)
    row = payload['row']
    mode = payload.get('rop_mode') or ('integral' if case.kind in {'pfr','flame','burner_profile'} else 'point')
    if mode not in {'integral','point'}:
        raise ValueError('ROP mode must be integral or point')
    integral = mode == 'integral'
    if isinstance(row, bool) or not isinstance(row, int):
        raise ValueError('ROP row must be an integer')
    inputs = case.mechanism.provenance['backend_inputs']['chemkin']
    for name in ('chem', 'therm', 'tran'):
        item = inputs.get(name)
        if item and file_hash(item['path']) != item['sha256']:
            raise ValueError('Frozen Chemkin input changed: '+name)
    # Cantera provides structure only. No kinetic rates are evaluated here.
    structure = load_gas(case.mechanism.path, case.mechanism.phase)
    index = structure.species_index(mapped)
    reactants = structure.reactant_stoich_coeffs[index, :]
    products = structure.product_stoich_coeffs[index, :]
    equations = structure.reaction_equations()
    ck = _load()
    try:
        with _working(directory):
            chemistry = _chemistry(ck, inputs)
            native_names = list(chemistry.species_symbols)
            order = species_order(case.mechanism.species, native_names)
            native_index = native_names.index(mapped)
            common_parameters=[]
            import cantera as ct
            for reaction in structure.reactions():
                rate=reaction.rate
                if type(rate).__name__ == 'ArrheniusRate' and reaction.third_body is None:
                    order_sum=sum(reaction.reactants.values())
                    common_parameters.append((rate.pre_exponential_factor*1000**(order_sum-1),
                        rate.temperature_exponent,rate.activation_energy/ct.gas_constant))
                else:
                    common_parameters.append(None)
            native_parameters=np.column_stack(chemistry.get_reaction_parameters())
            mapping = reaction_mapping([chemistry.get_gas_reaction_string(i+1)
                for i in range(chemistry.ii_gas)], equations,native_parameters,common_parameters)
            mixture = ck.Mixture(chemistry)
            with h5py.File(result['history_path'], 'r') as history:
                if history.attrs['case_id'] != case.id or not history.attrs.get('complete', True):
                    raise ValueError('Incomplete or mismatching history')
                if json.loads(history.attrs['species_names']) != case.mechanism.species:
                    raise ValueError('History species order differs from frozen mechanism')
                key = 'grid' if case.kind in {'flame', 'burner_profile'} else 'time'
                axis = history[key][:]
                if not len(axis) or not np.all(np.isfinite(axis)) or np.any(np.diff(axis) <= 0) or not 0 <= row < len(axis):
                    raise ValueError('Invalid history coordinate or selected row')
                if integral and case.kind == 'pfr' and (len(axis)<2 or abs(axis[0])>1e-12 or not np.isclose(axis[-1],case.condition.residence_time,rtol=1e-8,atol=1e-12)):
                    raise ValueError('PFR ROP requires complete inlet-to-outlet history')
                def rates(i):
                    mixture.temperature = float(history['temperature'][i])
                    mixture.pressure = float(history['pressure'][i])*10
                    fractions = np.asarray(history['mass_fractions'][i])[order]
                    if not np.all(np.isfinite(fractions)) or np.min(fractions)<0:
                        raise ValueError('Invalid stored mass fractions')
                    mixture.y = fractions
                    if int(ck.chemkin_version()) == 252:
                        # v252 KINGetGasReactionRates consumes X, while 0.2's
                        # helper passes Y. Native-source balance and reference
                        # rates verify this version-specific input convention.
                        from ansys.chemkin.core import chemkin_wrapper
                        forward=np.zeros(chemistry.ii_gas,dtype=np.double)
                        reverse=np.zeros_like(forward)
                        code=chemkin_wrapper.chemkin.KINGetGasReactionRates(
                            ctypes.c_int(chemistry.chemid),ctypes.c_double(mixture.temperature),
                            ctypes.c_double(mixture.pressure),np.ascontiguousarray(mixture.x),forward,reverse)
                        if code != 0:
                            raise ValueError(f'Native gas reaction rates failed: {code}')
                    else:
                        forward, reverse = mixture.rxn_rates()
                        forward, reverse = np.array(forward,copy=True), np.array(reverse,copy=True)
                    source = mixture.rop()
                    return contributions(reactants, products, np.asarray(forward)[mapping],
                                         np.asarray(reverse)[mapping], source[native_index])
                formation, destruction, net, error = rates(row)
                quadrature = None
                if integral:
                    total = np.zeros((3, len(equations))); coarse = np.zeros_like(total)
                    previous = coarse_previous = None
                    coarse_time = float(axis[0]); balance_integral = weighted_integral = 0.
                    inlet_volume = float(history['volume'][0]) if 'volume' in history else 1.
                    for i, coordinate in enumerate(axis):
                        f, d, n, current_error = rates(i)
                        error = max(error, current_error)
                        current = np.array([f,d,n])
                        balance = float(sum(n)); weighted = balance*(float(history['volume'][i])/inlet_volume if 'volume' in history else 1.)
                        if previous is not None:
                            step=float(coordinate-axis[i-1]); total += .5*(previous+current)*step
                            balance_integral += .5*(previous_balance+balance)*step
                            weighted_integral += .5*(previous_weighted+weighted)*step
                        if i == 0: coarse_previous=current.copy()
                        elif i%2 == 0 or i == len(axis)-1:
                            coarse += .5*(coarse_previous+current)*float(coordinate-coarse_time)
                            coarse_previous=current.copy(); coarse_time=float(coordinate)
                        previous=current; previous_balance=balance; previous_weighted=weighted
                    difference=float(np.max(abs(total-coarse)))
                    if difference > max(float(np.sum(total[:2]))*.01,1e-12):
                        raise ValueError('PFR native ROP quadrature unverified; reconstruct a denser trajectory')
                    formation,destruction,net=total
                    quadrature={'method':'trapezoid on every stored time row','rows':len(axis),
                        'interval':[float(axis[0]),float(axis[-1])],'passed':True,
                        'coarsened_absolute_difference':difference,
                        'reaction_balance_absolute_error':abs(float(sum(net))-balance_integral),
                        'volume_weighted_net_per_inlet_volume':weighted_integral}
                ranked=[int(i) for i in np.argsort(-(formation+destruction),kind='stable') if formation[i]+destruction[i]>0]
                selected=ranked[:payload.get('top_n',15)]
                tf,td=float(sum(formation)),float(sum(destruction))
                rows=[{'reaction_index':i,'reaction_number':i+1,'native_reaction_number':mapping[i]+1,
                    'equation':equations[i],'formation':float(formation[i]),'destruction':float(destruction[i]),
                    'net':float(net[i]),'formation_fraction':float(formation[i]/tf) if tf else None,
                    'destruction_fraction':float(destruction[i]/td) if td else None} for i in ranked]
                sample=sorted(set(np.linspace(0,len(axis)-1,min(payload.get('profile_points',200),len(axis)),dtype=int))|{row})
                profile=[]
                for i in sample:
                    current_net=rates(i)[2]
                    profile.append({'row':int(i),'coordinate':float(axis[i]),
                                    'net':[float(current_net[j]) for j in selected]})
                return {'backend':'chemkin','rates_backend':'chemkin','method':'Chemkin native qf/qr and species source',
                    'rop_definition':'gross_forward_reverse','species':species,'mechanism_species':mapped,'row':row,
                    'coordinate_kind':key,'snapshot':{'temperature':float(history['temperature'][row]),
                    'pressure':float(history['pressure'][row]),'coordinate':float(axis[row])},
                    'rate_unit':('mol/m2/s' if key=='grid' else 'mol/m3') if integral else 'mol/m3/s','rows':rows,'profile':profile,
                    'aggregation':'domain_integral' if integral else 'local_state','quadrature':quadrature,
                    'profile_rate_unit':'mol/m3/s','profile_reaction_indices':selected,
                    'profile_sampling':'original stored states; selected row included',
                    'totals':{'formation':tf,'destruction':td,'net':float(sum(net))},'balance_absolute_error':error,
                    'reaction_mapping':mapping,'compatibility':ck._pyteck_compatibility,
                    'native_rate_input_basis':'mole_fraction_v252' if int(ck.chemkin_version())==252 else 'pychemkin_helper',
                    'interpretation':'Chemical source only; gross forward/reverse flux, not normalized native net tables.'}
    finally:
        ck.done()
