from copy import deepcopy
from hashlib import sha256
import json

import pytest

from pyteck.respecth import backend_identity as identity
from pyteck.respecth.models import Condition, Mechanism, SimulationCase, digest
from tests.test_t12a_discovery_and_config import blocked_processes_and_pychemkin, fake_install


MECHANISM = b'! preserved non-UTF8 \xff\r\nELEMENTS H\r\nEND\r\nSPECIES H2 AR\r\nEND\r\n'
THERMO = b'THERMO\r\n! \xfe\r\nEND\r\n'
TRANSPORT = b'H2 1 38.0 2.92 0.0 0.79 280.0\r\n'
PARAMETERS = {'temperature_K': 1100, 'pressure_Pa': 202650, 'volume_m3': 2e-6,
              'end_time_s': 0.02, 'sample_interval_s': 0.001, 'rtol': 1e-8,
              'atol': 1e-12, 'mole_fractions': {'fuel': 0.25, 'AR': 0.75}}


def files(tmp_path):
    source = tmp_path / '源输入'
    source.mkdir()
    paths = [source / name for name in ('original.inp', 'thermal.dat', 'transport.dat')]
    for path, data in zip(paths, (MECHANISM, THERMO, TRANSPORT)):
        path.write_bytes(data)
    return paths


def call_preview(tmp_path, scratch, **options):
    from pyteck.respecth.backends.chemkin_cli import preview_chemkin_cli_inputs

    mechanism, thermo, transport = files(tmp_path)
    settings = dict(model='ignition', version='252', mechanism=mechanism, thermo=thermo,
                    transport=transport, parameters=deepcopy(PARAMETERS),
                    species_map={'fuel': 'H2'}, scratch_root=scratch)
    settings.update(options)
    return preview_chemkin_cli_inputs(**settings), (mechanism, thermo, transport)


@pytest.fixture
def short_scratch(tmp_path_factory):
    # Keep T07's 64-character root limit with the suite's isolated --basetemp.
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(prefix='ck-', dir=tmp_path_factory.getbasetemp()) as folder:
        # The suite uses the same private-directory implementation as T07.
        from pathlib import Path
        from pyteck.respecth.workspace_identity import _private_directory

        scratch = Path(folder) / 's'
        yield _private_directory(scratch)


@pytest.mark.parametrize('model', ('ignition', 'profile'))
def test_preview_native_bytes_and_units(tmp_path, short_scratch, model, blocked_processes_and_pychemkin):
    result, sources = call_preview(tmp_path, short_scratch, model=model)
    assert result['code'] == 'ok'
    run = short_scratch / result['preview_id']
    for src, name, expected in zip(sources, ('chem.inp', 'therm.dat', 'tran.dat'),
                                   (MECHANISM, THERMO, TRANSPORT)):
        assert src.read_bytes() == (run / name).read_bytes() == expected
        assert result['files'][name]['sha256'] == sha256(expected).hexdigest()
    assert result['phase'] == 'gas'
    assert result['species_map'] == {'fuel': 'H2'}
    assert result['fields']['PRES'] == {'si_value': 202650.0, 'si_unit': 'Pa',
                                        'written_value': 2.0, 'written_unit': 'atm'}
    assert result['fields']['VOL']['written_value'] == 2.0
    text = result['text']
    assert (run / 'reactor.inp').read_bytes() == text.encode('ascii')
    assert text.startswith('CONV\nENRG\n')
    assert 'REAC H2 0.25\n' in text
    assert text.endswith('END\n')
    assert len(result['template_sha256']) == 64
    assert result['files']['reactor.inp']['sha256'] == sha256(text.encode('ascii')).hexdigest()
    assert str(tmp_path) not in json.dumps(result)


@pytest.mark.parametrize('change,code', [
    ({'parameters': {key: value for key, value in PARAMETERS.items() if key != 'atol'}}, 'input_invalid'),
    ({'parameters': {**PARAMETERS, 'ASEN': 'ALL'}}, 'input_invalid'),
    ({'parameters': {**PARAMETERS, 'mole_fractions': {'H2\nEND': 1}}}, 'input_invalid'),
    ({'parameters': {**PARAMETERS, 'pressure_Pa': float('inf')}}, 'input_invalid'),
    ({'parameters': {**PARAMETERS, 'mole_fractions': {'missing': 1}}}, 'input_invalid'),
    ({'version': '251'}, 'unsupported_model'),
    ({'model': 'jsr'}, 'unsupported_model'),
])
def test_invalid_preview_writes_nothing(tmp_path, short_scratch, change, code, blocked_processes_and_pychemkin):
    result, _ = call_preview(tmp_path, short_scratch, **change)
    assert result['code'] == code
    assert not list(short_scratch.iterdir())
    assert 'text' not in result


def legacy_sample(backend):
    solver = {'backend': backend, 'rtol': 1e-9, 'atol': 1e-15,
              '_cache_software': {'python': '3.13.3', 'numpy': '2.3.3', 'scipy': '1.15.3'}}
    if backend == 'chemkin':
        solver.update(chemkin={'version': '252', 'ansys_dir': '/legacy/install'},
                      _backend_runtime={'package_version': '0.2.0', 'chemkin_version': '252',
                                        'capabilities': {'pfr': True}, 'compatibility': {'status': 'ok'}})
    mechanism = Mechanism('m', 'not-used', 'gas', 'a' * 64, {'fuel': 'H2'}, ['H2'], False,
                          {'backend_inputs': {'chemkin': {'scientific_identity': {'gas': 'frozen'}}}})
    return SimulationCase('id', 'e', 'g', [0], 'ignition',
                          Condition('temperature', 1100, 1100, 101325, {'H2': 1}),
                          mechanism, solver, [{'id': 'idt'}])


def legacy_hashes():
    result = {}
    for name in ('cantera', 'chemkin'):
        case = legacy_sample(name)
        result[name] = {
            'fingerprint': digest(identity.backend_fingerprint(case.config)),
            'solver_exact': digest(identity.solver_identity(case.config)),
            'solver_relaxed': digest(identity.solver_identity(case.config, relaxed=True)),
            'cache_exact': identity.cache_key(case, 'b' * 64, identity.engine_identity()),
            'cache_relaxed': identity.cache_key(case, 'b' * 64, identity.engine_identity(), relaxed=True),
        }
    return result


def test_cli_identity_uses_native_bytes_template_and_frozen_release(tmp_path, short_scratch,
                                                               blocked_processes_and_pychemkin):
    from pyteck.respecth.backends.chemkin_cli import doctor_chemkin_cli
    from pyteck.respecth.backends.chemkin_cli.identity import preview_identity

    install, _ = fake_install(tmp_path)
    report = doctor_chemkin_cli({'location': install}, model='ignition', environ={})
    preview, _ = call_preview(tmp_path, short_scratch)
    runtime, native = preview_identity(report, preview)
    case = legacy_sample('chemkin_cli')
    case.config['_backend_runtime'] = runtime
    case.mechanism.provenance['backend_inputs']['chemkin_cli'] = {'scientific_identity': native}
    key = lambda c: identity.cache_key(c, 'b' * 64, 'engine')
    base_key = key(case)
    assert identity.backend_fingerprint(case.config)['versions']['chemkin_version'] == '252'
    assert base_key not in {key(legacy_sample('cantera')), key(legacy_sample('chemkin'))}
    for field in ('build_id', 'template_sha256'):
        changed = deepcopy(case)
        changed.config['_backend_runtime'][field] = '0' * 64
        assert key(changed) != base_key
    changed = deepcopy(case)
    changed.mechanism.provenance['backend_inputs']['chemkin_cli']['scientific_identity']['inputs']['chem.inp'] = 'other'
    assert key(changed) != base_key
    changed = deepcopy(case)
    changed.config['chemkin_cli'] = {'location': 'other', 'max_workers': 6, 'retain_raw': 'all'}
    assert key(changed) == base_key



LEGACY_BASELINE = {
  "cantera": {
    "cache_exact": "1e3866837b078e14b6ddb4e06c7200757f5224706f6544048f369128362b714c",
    "cache_relaxed": "db39c3d2bb12cb3ffba86344d3ca3cf57144f5b86ba3af36f11a3a2b0eadab50",
    "fingerprint": "d4cd331aae05ecd5a51cdcb64bf2f2dcbd746043d5e3385a91a70bfe2cc9cc22",
    "solver_exact": "89e44f84e4942e25f4379e3ce92e5e34d852b19624905a070bf76510cd333044",
    "solver_relaxed": "fdca0ff9ddd45a604accc2e79a917cd0bd70ec3e51b3427ab561350112ffcf4e"
  },
  "chemkin": {
    "cache_exact": "d2090bf238280b68aed421d9768f7e533f0bfefc6076f24e950d6ff4ee62082a",
    "cache_relaxed": "21c0c61184fb536f823d24dbddfdefeb0cdd237c18b41f5740b0e2d3f37ca843",
    "fingerprint": "5038484f0f9cae342f4c1542f0b80cb00e8062cc64d7faa1cee5b17256845e18",
    "solver_exact": "ea428e29b4c00931198b91736fce851a1f4d6023e821c1414cd024c8878b3553",
    "solver_relaxed": "e13ee3eec865a111dc3e2aaadc533be0249f1f6929c4f4589d0c4f8847707773"
  }
}

def test_legacy_backend_hashes_match_sealed_baseline():
    assert legacy_hashes() == LEGACY_BASELINE
    for backend in ('cantera', 'chemkin'):
        case = legacy_sample(backend)
        baseline = identity.solver_identity(case.config)
        case.config['chemkin_cli'] = {'location': 'inactive'}
        assert identity.solver_identity(case.config) == baseline



def test_scratch_rejected_before_probe_for_protected_root(tmp_path, short_scratch,
                                                         blocked_processes_and_pychemkin):
    result, _ = call_preview(tmp_path, short_scratch, protected_roots=(short_scratch.parent,))
    assert result == {'code': 'input_invalid', 'reason': 'scratch_root_overlaps_protected_root'}
    assert not list(short_scratch.iterdir())


def test_preview_requires_native_inp_and_thermo(tmp_path, short_scratch,
                                                blocked_processes_and_pychemkin):
    result, _ = call_preview(tmp_path, short_scratch, thermo=tmp_path / 'missing-thermo.dat')
    assert result == {'code': 'input_invalid', 'reason': 'unreadable_native_file: therm.dat'}
    assert not list(short_scratch.iterdir())


def test_optional_transport_and_distinct_preview_ids(tmp_path, short_scratch,
                                                     blocked_processes_and_pychemkin):
    from pyteck.respecth.backends.chemkin_cli import preview_chemkin_cli_inputs

    first, (mechanism, thermo, _) = call_preview(tmp_path, short_scratch, transport=None)
    second = preview_chemkin_cli_inputs(model='ignition', version='252', mechanism=mechanism,
                                        thermo=thermo, parameters=PARAMETERS,
                                        species_map={'fuel': 'H2'}, scratch_root=short_scratch)
    assert first['code'] == second['code'] == 'ok'
    assert first['preview_id'] != second['preview_id']
    assert first['files'] == second['files']
    assert 'tran.dat' not in first['files']

