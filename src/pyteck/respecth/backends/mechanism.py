"""Content-addressed, read-only input snapshots for the Chemkin backend."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
import io
import shutil

from ..models import digest, file_hash
from .process import run_native


def prepare_chemkin_mechanism(mechanism, options, directory):
    """Prepare native inputs while retaining the common YAML mechanism contract."""
    import cantera as ct
    from cantera.yaml2ck import convert
    from ..gas_io import load_gas
    original = mechanism.provenance.get('inputs', {})
    source = original.get('path', {}).get('path', mechanism.path)
    native_input = Path(source).suffix.lower() == '.inp'
    identity = digest({'mechanism':mechanism.sha256, 'cantera':ct.__version__,
                       'conversion':'native-input' if native_input else 'yaml2ck', 'adapter':1})
    target = Path(directory).resolve()/'chemkin'/identity
    target.mkdir(parents=True, exist_ok=True)
    inputs = {}
    log = target/'conversion.log'
    if native_input:
        for native, key in [('chem', 'path'), ('therm', 'thermo'), ('tran', 'transport')]:
            item = original.get(key)
            if not item:
                if native == 'therm':
                    raise ValueError('CHEMKIN requires explicit thermo input')
                continue
            path = Path(item['path'])
            if file_hash(path) != item['sha256']:
                raise ValueError('Mechanism source changed after preparation: ' + str(path))
            destination = target/(native + path.suffix)
            if not destination.exists():
                shutil.copy2(path, destination)
            elif file_hash(destination) != item['sha256']:
                raise ValueError('Prepared native input hash mismatch: ' + str(destination))
            inputs[native] = {'path':str(destination), 'sha256':file_hash(destination)}
        log.write_text('Original CHEMKIN input snapshots; no YAML round trip.\n', encoding='utf-8')
    else:
        gas = load_gas(mechanism.path, mechanism.phase)
        if getattr(gas, 'thermo_model', '') != 'ideal-gas':
            raise ValueError('Chemkin backend currently requires an ideal-gas mechanism')
        paths = {'chem':target/'chem.inp', 'therm':target/'therm.dat'}
        if mechanism.transport:
            paths['tran'] = target/'tran.dat'
        text = io.StringIO()
        try:
            if not all(p.exists() for p in paths.values()):
                with redirect_stdout(text), redirect_stderr(text):
                    convert(gas, mechanism_path=paths['chem'], thermo_path=paths['therm'],
                            transport_path=paths.get('tran'), overwrite=True)
        except Exception as exc:
            text.write('\nyaml2ck failed: '+str(exc))
            raise ValueError('Cannot export this mechanism losslessly to CHEMKIN: '+str(exc)) from exc
        finally:
            if text.getvalue() or not log.exists():
                log.write_text(text.getvalue() or 'Reused content-addressed yaml2ck inputs.\n', encoding='utf-8')
        inputs = {key:{'path':str(path), 'sha256':file_hash(path)} for key,path in paths.items()}
    # Native preprocessing always occurs in a separate disposable process.
    checked = run_native('preprocess', inputs, options, target, timeout=min(options.get('timeout_seconds',1800),1800))
    checked.pop('_execution', None)
    species = checked.get('species', [])
    if len(species) != len(set(species)) or set(species) != set(mechanism.species):
        raise ValueError('Chemkin preprocessor species disagree with the prepared mechanism')
    gas = load_gas(mechanism.path, mechanism.phase)
    if checked.get('n_reactions') != gas.n_reactions:
        raise ValueError('Chemkin preprocessor reaction count differs from the prepared mechanism')
    if mechanism.transport and not checked.get('transport'):
        raise ValueError('Chemkin preprocessor did not load required transport data')
    prepared = {**inputs, 'conversion_log':str(log), 'conversion': 'native-input' if native_input else 'yaml2ck',
                'conversion_version':ct.__version__, 'summaryfile':checked.get('summaryfile',''),
                'n_reactions':checked['n_reactions'], 'species':species, 'transport':checked.get('transport',False)}
    prepared['scientific_identity'] = {
        'inputs': {key:item['sha256'] for key,item in inputs.items()},
        'conversion':prepared['conversion'], 'conversion_version':ct.__version__,
        'n_reactions':checked['n_reactions'], 'species':species,
        'transport':checked.get('transport',False),
    }
    provenance = {**mechanism.provenance, 'backend_inputs':{
        **mechanism.provenance.get('backend_inputs', {}), 'chemkin':prepared}}
    return replace(mechanism, provenance=provenance)
