from pathlib import Path
from types import SimpleNamespace

import pytest

from pyteck.respecth.backends import process
from pyteck.respecth.backends.analysis import validate_native_inputs
from pyteck.respecth.models import file_hash


def test_native_inputs_require_exact_frozen_snapshots(tmp_path):
    chem = tmp_path/'chem.inp'
    chem.write_text('frozen input')
    entry = {'path': str(chem), 'sha256': file_hash(chem)}
    case = SimpleNamespace(mechanism=SimpleNamespace(provenance={
        'backend_inputs': {'chemkin': {'chem': entry, 'therm': entry}}}))
    validate_native_inputs(case)
    chem.write_text('changed input')
    with pytest.raises(ValueError, match='missing or changed'):
        validate_native_inputs(case)


def test_native_artifacts_survive_temporary_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(process, '_CHILD', '''
import json,pathlib,sys
artifact=pathlib.Path.cwd()/'matrix.h5'
artifact.write_bytes(b'original matrix bytes')
pathlib.Path(sys.argv[2]).write_text(json.dumps({'ok':True,'result':{
    '_artifacts':{'sensitivity_path':str(artifact)}}}))
''')
    result = process.run_native('probe', {}, {}, tmp_path/'output')
    artifact = Path(result['sensitivity_path'])
    assert artifact.is_relative_to(tmp_path/'output')
    assert artifact.read_bytes() == b'original matrix bytes'


def test_native_artifact_cannot_escape_working_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(process, '_CHILD', '''
import json,pathlib,sys
pathlib.Path(sys.argv[2]).write_text(json.dumps({'ok':True,'result':{
    '_artifacts':{'sensitivity_path':sys.executable}}}))
''')
    with pytest.raises(process.NativeExecutionError, match='escaped'):
        process.run_native('probe', {}, {}, tmp_path/'output')
