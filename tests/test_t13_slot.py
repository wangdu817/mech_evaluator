from functools import partial
import json
import os
from pathlib import Path
import shutil
import time

import pytest

from pyteck.respecth.models import CaseResult
from pyteck.respecth.slot_worker import SlotWorker
from pyteck.respecth.task_executor import TaskExecutor


def _slot_probe(case, marker=None):
    cwd = Path.cwd()
    if marker:
        import subprocess
        import sys
        process = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(60)'])
        Path(marker).write_text(str(process.pid), encoding='ascii')
        time.sleep(60)
    return CaseResult(case['id'], 'success', metadata={
        'cwd': str(cwd), 'temp': os.environ['TEMP'], 'pid': os.getpid()})


@pytest.mark.skipif(os.name != 'nt', reason='Windows Job evidence required')
def test_slot_reuse_rotation_and_forced_cleanup(tmp_path_factory, record_property):
    from pyteck.respecth.runner import _slot_scratch

    workspace = tmp_path_factory.getbasetemp() / ('很长的工作区' * 14)
    workspace.mkdir()
    with _slot_scratch(workspace) as scratch:
        with TaskExecutor(1, worker_factory=partial(SlotWorker, scratch=scratch)) as pool:
            paths = []
            for index in range(9):
                result = pool.submit(_slot_probe, {'id': f'case-{index}'}).result(timeout=20)
                cwd = Path(result.metadata['cwd'])
                assert cwd.is_relative_to(scratch) and not cwd.is_relative_to(workspace)
                assert cwd.is_dir() and str(cwd).isascii() and result.metadata['cwd'] == result.metadata['temp']
                paths.append(cwd)
            assert len(set(paths[:8])) == 1 and paths[8] != paths[0]
            assert not paths[0].exists()
            marker = Path(scratch) / 'started'
            future = pool.submit(_slot_probe, {'id': 'kill-case'}, str(marker))
            deadline = time.monotonic() + 15
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            assert marker.exists()
            assert pool.skip_case(run_id=future.identity.run_id, attempt_id=future.identity.attempt_id,
                                  task_id=future.identity.task_id, case_id='kill-case')
            assert future.result(timeout=10).status == 'skipped'
        assert not paths[8].exists()
        marker.unlink()
        assert not list(Path(scratch).iterdir())
        records = pool.retirement_evidence
        record_property('slot_retirements', json.dumps(records))
        assert [item['generation'] for item in records] == [1, 2]
        assert records[-1]['forced'] and records[-1]['members_before'] >= 2
        for evidence in records:
            assert evidence['verified'] and evidence['scratch_cleaned']
            assert evidence['members_after'] == evidence['handles_after'] == 0
    assert not Path(scratch).exists()


def test_g6_runner_preserves_t06_t07_bindings(tmp_path_factory, monkeypatch, record_property):
    from pyteck.respecth import runner
    from pyteck.respecth.backend_identity import cache_key
    from pyteck.respecth.models import RunConfig, case_from_dict, file_hash
    from pyteck.respecth.project_repository import _BINDINGS, _rewrite_paths

    base = tmp_path_factory.getbasetemp()
    workspace = base / ('阶段计算' * 21)
    workspace.mkdir()
    monkeypatch.setenv('PYTECK_WORKSPACE', str(workspace))
    out = workspace / 'run'
    examples = Path(__file__).resolve().parents[1] / 'examples/respecth'
    scenario = workspace / 'experiment.xml'
    mechanism = workspace / 'mechanism.yaml'
    shutil.copyfile(examples / 'synthetic-jsr.xml', scenario)
    shutil.copyfile(examples / 'mechanisms/h2o2.yaml', mechanism)
    config = RunConfig.from_dict({'datasets': [str(scenario)], 'output': str(out), 'workers': 1,
             'mechanisms': [{'id': 'm', 'path': str(mechanism)}], 'grid': {'enabled': False}})
    snapshots = {}
    original = runner._stage_slot_history

    def inspect_staging(result, source, journal):
        staged = original(result, source, journal)
        digest = file_hash(result.history_path)
        assert file_hash(staged.history_path) == digest
        assert result.metadata == staged.metadata
        assert str(source).isascii() and not source.is_relative_to(workspace)
        snapshots[result.case_id] = digest
        return staged

    monkeypatch.setattr(runner, '_stage_slot_history', inspect_staging)
    run = runner.run_project(config)
    assert run['status'] == 'completed' and len(snapshots) == 2
    assert all(result['status'] == 'success' for result in run['results'])
    for result, case_data in zip(run['results'], run['cases']):
        history = Path(result['history_path'])
        assert history.is_relative_to(out)
        metadata = result['metadata']
        assert file_hash(history) == snapshots[result['case_id']] == metadata['history_receipt']['sha256']
        case = case_from_dict(case_data)
        exact = cache_key(case, case.config['_cache_xml'], case.config['_cache_engine'])
        assert metadata['cache_identity']['exact'] == exact
        bindings = {**case_data['config'], **metadata}
        assert _BINDINGS <= bindings.keys()
        projection = _rewrite_paths(bindings, [(str(workspace), '@revision/runs')])
        assert {name: bindings[name] for name in _BINDINGS} == {name: projection[name] for name in _BINDINGS}
    record_property('g6_history_sha256', json.dumps(snapshots))
    record_property('g6_workspace_length', len(str(workspace)))
    assert all(item['scratch_cleaned'] for item in run['execution']['slot_retirements'])


def test_three_cache_namespaces_and_production_refusal(tmp_path, monkeypatch):
    from pyteck.respecth import runner
    from pyteck.respecth.backend_identity import cache_key, engine_identity
    from pyteck.respecth.backends.analysis import CHEMKIN_CLI_ANALYSIS_CAPABILITIES, compute_sensitivity
    from pyteck.respecth.backends.chemkin_cli import discovery
    from pyteck.respecth.models import RunConfig
    from tests.test_t12a_input_preview import LEGACY_BASELINE, legacy_hashes, legacy_sample

    def forbidden(*args, **kwargs):
        pytest.fail('Production gate or analysis attempted runtime discovery')

    monkeypatch.setattr(discovery, '_discover', forbidden)
    assert legacy_hashes() == LEGACY_BASELINE
    engine = engine_identity(scoped=True)
    native = legacy_sample('chemkin')
    cantera = legacy_sample('cantera')
    command_line = legacy_sample('chemkin_cli')
    command_line.config['_backend_runtime'] = {'chemkin_version': '252'}
    cases = (native, cantera, command_line)
    for relaxed in (False, True):
        assert len({cache_key(case, 'xml', engine, relaxed=relaxed) for case in cases}) == 3
    with pytest.raises(ValueError, match='T14 qualification'):
        runner.run_project(RunConfig([], [], str(tmp_path / 'untouched'), solver={'backend': 'chemkin_cli'}))
    assert not (tmp_path / 'untouched').exists()
    assert set(CHEMKIN_CLI_ANALYSIS_CAPABILITIES) == {'rop', 'sensitivity'}
    assert all(not value['supported'] for value in CHEMKIN_CLI_ANALYSIS_CAPABILITIES.values())
    with pytest.raises(ValueError, match='no qualified diagnostic export'):
        compute_sensitivity(command_line, None, None, [], None)

