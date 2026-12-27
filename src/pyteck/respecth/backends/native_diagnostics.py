"""Native Chemkin ASEN calculation through the official reactor and exporter.

Call only from an owned disposable native process. The v252 CFD API allocates
insufficient DASPK workspace when ASEN is added late, so use the official
GenericClosed solver which sizes its workspace from the complete keyword deck.
"""
from pathlib import Path
import json
import math
import os
import re
import shutil
import subprocess
import hashlib

import numpy as np

from .compatibility import UnsupportedNativeAPI


def equation_key(equation):
    """Canonical stoichiometry, merging repeated terms without reordering reactions."""
    text = ''.join(equation.split())
    parts = re.split(r'(<=>|=>|=)', text)
    if len(parts) != 3:
        raise ValueError('Unrecognized native reaction equation')
    def side(value):
        collider = tuple(re.findall(r'\(\+([^()]+)\)', value))
        value = re.sub(r'\(\+[^()]+\)', '', value)
        counts = {}
        for term in value.split('+'):
            match = re.fullmatch(r'([0-9]*\.?[0-9]+)?([A-Za-z_][A-Za-z0-9_()\-]*)', term)
            if not match:
                raise ValueError('Unsupported reaction species token: '+term)
            coefficient = float(match[1] or 1.)
            counts[match[2]] = counts.get(match[2],0.) + coefficient
        return tuple(sorted(counts.items())), collider
    return side(parts[0]), parts[1] != '=>', side(parts[2])


def _runtime_environment(installation):
    root = Path(installation)
    env = os.environ.copy()
    paths = [root/'reaction/chemkin.win64/bin',
             root/'tp/IntelCompiler/2023.1.0/winx64',
             root/'tp/IntelMKL/2023.1.0/winx64',
             root/'tp/zlib/1.2.13/winx64', root/'tp/zlib/winx64']
    env['PATH'] = os.pathsep.join(str(p) for p in paths if p.is_dir()) + os.pathsep + env.get('PATH', '')
    return env


def _command(executable, args, directory, env, name):
    with (directory/(name+'.stdout.log')).open('wb') as out, (directory/(name+'.stderr.log')).open('wb') as err:
        p = subprocess.run([str(executable), *map(str, args)], cwd=directory,
                           env=env, stdout=out, stderr=err,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if p.returncode:
        raise RuntimeError(f'Chemkin {name} exited with code {p.returncode}')


def run_analysis(payload, directory):
    from ..models import case_from_dict
    from .native import _load, _chemistry, _working
    from .diagnostic_io import read_ckcsv
    case = case_from_dict(payload['case'])
    if case.kind not in {'pfr', 'profile', 'ignition'}:
        raise UnsupportedNativeAPI('Native sensitivity output is not yet validated for '+case.kind)
    target_key = payload['target_key']
    temperature = target_key == 'temperature_at_fixed_time'
    if case.kind == 'ignition' and not temperature:
        raise UnsupportedNativeAPI('Ignition sensitivity supports fixed-time temperature only')
    target = next((t for t in case.targets if t['key'] == target_key), None)
    if not temperature and target is None:
        raise ValueError('Sensitivity target must belong to this case')
    endpoint = (float(payload['reference_time']) if temperature else
                float(target.get('coordinate', case.condition.scan_value)) if case.kind == 'profile'
                else float(case.condition.residence_time))
    if not math.isfinite(endpoint) or endpoint <= 0:
        raise ValueError('Native sensitivity requires a positive finite endpoint')
    if temperature and endpoint > float(case.config['time_end']):
        raise ValueError('Temperature sensitivity time exceeds the original integration domain')
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    with _working(directory):
        ck = _load()
        try:
            chemistry = _chemistry(ck, case.mechanism.provenance['backend_inputs']['chemkin'])
            names = list(chemistry.species_symbols)
            if set(names) != set(case.mechanism.species):
                raise ValueError('Native sensitivity species differ from the archived mechanism')
            equations = [chemistry.get_gas_reaction_string(i+1) for i in range(chemistry.ii_gas)]
            native_count = chemistry.ii_gas
            native_parameters = np.column_stack(chemistry.get_reaction_parameters())
            installation = Path(ck.ansys_dir)
            runtime = str(ck.chemkin_version())
            expected_runtime = case.config.get('_backend_runtime', {}).get('chemkin_version')
            if expected_runtime and runtime != str(expected_runtime):
                raise ValueError('Native sensitivity runtime differs from the original case')
            gas_link = Path(chemistry._gas_link).resolve()
        finally:
            ck.done()
        bin_dir = installation/'reaction/chemkin.win64/bin'
        if os.name != 'nt':
            raise UnsupportedNativeAPI('Official sensitivity executable path is validated on Windows only')
        executable = bin_dir/'CKReactorGenericClosed.exe'
        exporter = bin_dir/'GetSolution.exe'
        if not executable.is_file() or not exporter.is_file():
            raise UnsupportedNativeAPI('Official Chemkin sensitivity solver/GetSolution is unavailable')
        shutil.copy2(installation/'reaction/chemkin.win64/data/chemkindata.dtd', directory/'chemkindata.dtd')
        intervals = max(100, int(case.config.get('history_min_intervals', 100)))
        composition = {}
        for name, value in case.condition.composition.items():
            mapped = case.mechanism.species_map.get(name, name)
            composition[mapped] = composition.get(mapped, 0.) + float(value)
        total = sum(composition.values())
        if total <= 0 or any(x < 0 for x in composition.values()):
            raise ValueError('Invalid native sensitivity initial composition')
        lines = ['CONP' if case.kind == 'pfr' else 'CONV',
                 'TGIV' if case.kind == 'pfr' else 'ENRG',
                 f'TEMP {case.condition.temperature:.17g}',
                 f'PRES {case.condition.pressure/101325.:.17g}',
                 f'VOL {(case.condition.volume or 1.)*1e6:.17g}',
                 f'TIME {endpoint:.17g}', f'DTSV {endpoint/intervals:.17g}',
                 f'STPT {endpoint/intervals:.17g}',
                 f'ATOL {case.config["atol"]:.17g}', f'RTOL {case.config["rtol"]:.17g}']
        lines += [f'REAC {name} {value/total:.17g}' for name, value in composition.items()]
        # ASEN ALL ensures native pressure derivatives remain available for C.
        lines += ['ASEN TEMP' if temperature else 'ASEN ALL', 'EPST 0', 'EPSS 0',
                  'ATLS 1e-10', 'RTLS 1e-6', 'END']
        (directory/'analysis.inp').write_text('\n'.join(lines)+'\n', encoding='ascii')
        env = _runtime_environment(installation)
        _command(executable, ['-i','analysis.inp','-o','analysis.out','-x','analysis.zip','-c',gas_link], directory, env, 'solver')
        output = (directory/'analysis.out').read_text(encoding='utf-8', errors='replace')
        if 'TASK INTERRUPTED' in output or 'THE SPECIFIED END TIME HAS BEEN REACHED' not in output:
            raise RuntimeError('Native sensitivity did not reach the requested endpoint; inspect analysis.out')
        if not (directory/'analysis.zip').is_file():
            raise RuntimeError('Native sensitivity did not write XML Solution')
        _command(exporter, ['-all','analysis.zip'], directory, env, 'getsolution')
        path = directory/'CKSoln.ckcsv'
        blocks = read_ckcsv(path)
        state = next(b for b in blocks if b.name == 'solution_no_1')
        sen = next(b for b in blocks if b.name == 'sensitivity_for_solution_no_1')
        times = state.row('Time').values
        if not math.isclose(float(times[-1]), endpoint, rel_tol=1e-7, abs_tol=1e-15):
            raise ValueError('Native sensitivity output does not cover the requested fixed time')
        name = 'Temperature' if temperature else 'Mole_fraction_'+case.mechanism.species_map.get(target['species'], target['species'])
        sensitivity_name = 'Temperature' if temperature else case.mechanism.species_map.get(target['species'], target['species'])
        baseline = float(state.row(name).values[-1])
        if temperature:
            import h5py
            with h5py.File(payload['result']['history_path'],'r') as saved:
                axis = np.asarray(saved['time'])
                if endpoint < axis[0] or endpoint > axis[-1]:
                    raise ValueError('Temperature sensitivity reference time lies outside saved history')
                original = float(np.interp(endpoint,axis,np.asarray(saved['temperature'])))
        else:
            original = float(payload['result']['predictions'][target_key])
        concentration_target = not temperature and target['units'] in {'mol/m3','mol/cm3'}
        if not concentration_target and abs(baseline-original) > max(abs(original)*case.config.get('validation_relative',.01),case.config.get('validation_absolute',1e-10)):
            raise ValueError('Native sensitivity baseline differs from the archived observable')
        from ..gas_io import load_gas
        structure = load_gas(case.mechanism.path,case.mechanism.phase)
        canonical = structure.reaction_equations()
        normalize = equation_key
        if len(canonical) != native_count or any(normalize(a)!=normalize(b) for a,b in zip(canonical,equations)):
            raise ValueError('Native sensitivity reaction ordering differs from prepared mechanism')
        common_parameters = []
        import cantera as ct
        for reaction in structure.reactions():
            rate = reaction.rate
            if type(rate).__name__ == 'ArrheniusRate' and reaction.third_body is None:
                order_sum = sum(reaction.reactants.values())
                common_parameters.append((rate.pre_exponential_factor*1000**(order_sum-1),rate.temperature_exponent,rate.activation_energy/ct.gas_constant))
            else:
                common_parameters.append(None)
        from .rop import reaction_mapping
        verified_mapping = reaction_mapping(equations,canonical,native_parameters,common_parameters)
        if verified_mapping != list(range(native_count)):
            raise UnsupportedNativeAPI('Native SEN requires a verified stable reaction ordering')
        found = {}
        for row in sen.rows:
            match = re.fullmatch(re.escape(sensitivity_name)+r'_Sens_(.+)_GasRxn#(\d+)',row.name)
            if match:
                number = int(match[2])
                if not 1 <= number <= native_count or normalize(match[1]) != normalize(equations[number-1]):
                    raise ValueError('Native sensitivity reaction label mismatch')
                found[number-1] = float(row.values[-1])
        requested = payload['reaction_indices']
        missing_requested = sorted(set(requested)-found.keys())
        if missing_requested:
            raise ValueError('Native sensitivity output omitted requested reaction numbers: ' +
                             ', '.join(str(i+1) for i in missing_requested))
        floor = payload.get('zero_floor',1e-20)
        rows = [{'reaction_index':i,'reaction_number':i+1,'equation':equations[i],
                 'coefficient':found[i] if abs(baseline)>floor else None,
                 'derivative':found[i]*baseline if abs(baseline)>floor else None,
                 'status':'success' if abs(baseline)>floor else 'unverified',
                 'tolerance_check_passed':None} for i in requested]
        import h5py
        matrix_path = directory/'native_sensitivity.h5'
        complete_species_matrix = not temperature
        with h5py.File(matrix_path,'w') as matrix:
            matrix.attrs.update(schema_version=1,case_id=case.id,
                                mechanism_sha256=case.mechanism.sha256,backend='chemkin',
                                complete=True,time=endpoint,tolerance_verification=False,
                                method='Chemkin native ASEN equations; official GenericClosed/GetSolution',
                                normalization='local logarithmic',Y_available=False,C_available=False)
            matrix.create_dataset('reaction_indices',data=requested)
            matrix.create_dataset('equations',data=[equations[i] for i in requested],dtype=h5py.string_dtype('utf-8'))
            if temperature:
                matrix.create_dataset('temperature/baseline',data=baseline)
                matrix.create_dataset('temperature/coefficient',data=[found[i] for i in requested])
            else:
                all_baselines = []
                all_derivatives = []
                for species in case.mechanism.species:
                    x = float(state.row('Mole_fraction_'+species).values[-1])
                    coeffs = {}
                    for native_row in sen.rows:
                        match = re.fullmatch(re.escape(species)+r'_Sens_(.+)_GasRxn#(\d+)',native_row.name)
                        if match:
                            coeffs[int(match[2])-1] = float(native_row.values[-1])
                    available = all(i in coeffs for i in requested) and abs(x)>floor
                    complete_species_matrix = complete_species_matrix and available
                    all_baselines.append(x)
                    all_derivatives.append([x*coeffs[i] if available else np.nan for i in requested])
                matrix.create_dataset('species',data=case.mechanism.species,dtype=h5py.string_dtype('utf-8'))
                matrix.create_dataset('X/baseline',data=all_baselines)
                matrix.create_dataset('X/derivative',data=all_derivatives,compression='gzip',shuffle=True)
                x = np.asarray(all_baselines)
                dx = np.asarray(all_derivatives)
                weights = load_gas(case.mechanism.path,case.mechanism.phase).molecular_weights
                y = x*weights/(x@weights)
                weighted_sx = np.sum(y[:,None]*np.divide(dx,x[:,None],out=np.zeros_like(dx),where=x[:,None]>0),axis=0)
                total_c = float(state.row('Pressure').values[-1])/10./(8.31446261815324*float(state.row('Temperature').values[-1]))
                if case.kind == 'profile':
                    for field in ('Mass','Volume'):
                        values = state.row(field).values
                        if not np.allclose(values,values[0],rtol=1e-6,atol=1e-30):
                            raise ValueError('Concentration sensitivity requires constant native mass/volume')
                    dc = total_c*(dx-x[:,None]*weighted_sx)
                else:
                    for field in ('Pressure','Temperature'):
                        values = state.row(field).values
                        if not np.allclose(values,values[0],rtol=1e-6,atol=1e-30):
                            raise ValueError('PFR concentration sensitivity requires fixed native pressure/temperature')
                    dc = total_c*dx
                matrix.create_dataset('C/baseline',data=x*total_c)
                matrix.create_dataset('C/derivative',data=dc,compression='gzip',shuffle=True)
                matrix.attrs['C_available'] = complete_species_matrix
                matrix.attrs['complete'] = complete_species_matrix
                if concentration_target:
                    if not complete_species_matrix:
                        raise UnsupportedNativeAPI('Concentration conversion requires a complete raw species derivative matrix; native export omitted data')
                    species_index = case.mechanism.species.index(sensitivity_name)
                    baseline = float(x[species_index]*total_c)
                    if abs(baseline-original)>max(abs(original)*case.config.get('validation_relative',.01),case.config.get('validation_absolute',1e-10)):
                        raise ValueError('Native concentration baseline differs from archived observable')
                    for column,item in enumerate(rows):
                        item['derivative'] = float(dc[species_index,column])
                        item['coefficient'] = item['derivative']/baseline if abs(baseline)>floor else None
        return {'target_key':target_key,'baseline':baseline,'reference_time':endpoint,
                'reaction_indices':requested,'rows':rows,'zero_floor':floor,
                'method':'Chemkin native ASEN equations; official GenericClosed/GetSolution',
                'backend':'chemkin','chemkin_version':runtime,'native_solves':1,
                'cached_baseline':original,
                'planned_perturbed_solves':0,'tolerance_verification':False,
                'computed_reaction_count':native_count,'normalization':'local logarithmic',
                'exported_reaction_count':len(found),
                'omitted_reaction_indices':sorted(set(range(native_count))-found.keys()),
                'requested_reactions_complete':True,
                'parameter_definition':'Chemkin native gas reaction A-factor sensitivity',
                'exporter_sha256':hashlib.sha256(exporter.read_bytes()).hexdigest(),
                'solver_executable_sha256':hashlib.sha256(executable.read_bytes()).hexdigest(),
                'is_ignition_delay_proxy':temperature,
                'all_species_complete':complete_species_matrix,
                '_artifacts':{'native_output_path':str(directory/'analysis.out'),
                              'native_ckcsv_path':str(path),'native_input_path':str(directory/'analysis.inp'),
                              'all_species_path' if complete_species_matrix else 'sensitivity_matrix_path':str(matrix_path)}}
