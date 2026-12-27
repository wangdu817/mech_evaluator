"""T02 regressions on isolated project/source copies."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace

import h5py
import pytest

from pyteck.respecth import live_snapshot, project_repository as repo
from pyteck.respecth.project_actions import open_project, prepare_latest_result_save, save_current_project
from pyteck.respecth.project_storage import new_session


def _write(path, data):
    path.write_text(json.dumps(data), encoding='utf-8')


def _hashes(directory):
    return {p.relative_to(directory).as_posix(): {
        'bytes': p.stat().st_size, 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
        for p in sorted(directory.rglob('*')) if p.is_file()}


def _batch(session, state):
    run = session / 'runs/main'
    run.mkdir(parents=True)
    (run / 'cache').mkdir()
    (run / 'inputs').mkdir()
    (run / 'inputs/a.xml').write_bytes(b'<experiment/>')
    cases = [{'id': name, 'mechanism': {'id': 'gas'}} for name in ('a', 'b')]
    status = {'zero': 'running', 'partial': 'running', 'failed': 'failed',
              'cancelled': 'cancelled', 'success': 'completed'}[state]
    rows = []
    if state in {'partial', 'success'}:
        for case in cases[:1] if state == 'partial' else cases:
            history = run / 'cache' / (case['id'] + '.h5')
            with h5py.File(history, 'w') as hdf:
                hdf.attrs['case_id'] = case['id']
                hdf['temperature'] = [300., 302.]
                hdf['mole_fractions'] = [[1.], [1.]]
            record = {'case_id': case['id'], 'status': 'success',
                      'history_path': str(history), 'predictions': {'OH': 1.},
                      'validation': {'passed': True, 'method': 'solver_completion'}}
            rows.append(record)
            _write(run / 'cache' / (case['id'] + '.json'), record)
    elif state != 'zero':
        rows = [{'case_id': case['id'], 'status': state, 'reason': 'fixture'} for case in cases]
    _write(run / 'manifest.json', {'status': status, 'created_utc': session.name,
                                  'config': {}, 'cases': cases, 'results': rows if status != 'running' else []})
    (run / 'figures').mkdir()
    (run / 'figures/a.svg').write_bytes(b'<svg/>')
    return run


@pytest.mark.parametrize('b_state', ['zero', 'partial', 'failed', 'cancelled', 'success'])
def test_saved_a_survives_b_session_disposal_and_reopen(tmp_path, monkeypatch, b_state):
    monkeypatch.setattr(live_snapshot, 'project_root', lambda: tmp_path)
    a_session = new_session(tmp_path)
    a = _batch(a_session, 'success')
    state = {'session_workspace': str(a_session), 'output': str(a), 'config_text': 'workers: 1'}
    prepare_latest_result_save(state)
    first = save_current_project(tmp_path, state, name='A and B')
    project = repo.project_for_revision(first)
    original = _hashes(first / 'runs/main')
    shutil.rmtree(a_session)
    b_session = new_session(tmp_path)
    b = _batch(b_session, b_state)
    state.update(session_workspace=str(b_session), output=str(b), config_text='workers: 2')
    prepare_latest_result_save(state)
    second = save_current_project(tmp_path, state)
    assert save_current_project(tmp_path, state) == second
    shutil.rmtree(b_session)
    reopened = repo.open_revision(project)
    assert _hashes(reopened / 'runs/main') == original, 'Archived A changed or disappeared'
    view = repo.materialize_revision(reopened, tmp_path / 'reopen')
    a_manifest = json.loads((view / 'runs/main/manifest.json').read_text(encoding='utf-8'))
    for result in a_manifest['results']:
        archived = 'cache/' + result['case_id'] + '.h5'
        assert hashlib.sha256(Path(result['history_path']).read_bytes()).hexdigest() == original[archived]['sha256']
    other = [p for p in (reopened / 'runs').iterdir() if p.name != 'main']
    expected = {'partial': 'snapshot', 'failed': 'failed', 'cancelled': 'cancelled', 'success': 'completed'}
    if b_state == 'zero':
        assert not other
    else:
        assert len(other) == 1
        manifest = json.loads((other[0] / 'manifest.json').read_text(encoding='utf-8'))
        assert manifest['status'] == expected[b_state]
        if b_state == 'partial':
            assert manifest['snapshot']['completeness'] == 'partial'
            assert [r['status'] for r in manifest['results']] == ['success', 'pending_at_snapshot']
    save_current_project(tmp_path, state, confirmed_removed=['runs/main'])
    removed = repo.open_revision(project)
    assert not (removed / 'runs/main').exists()
    assert {p.name for p in other} == {Path(p).name for p in repo.run_directories(removed)}
    _write(tmp_path / 'reopen-receipt.json', {'b_state': b_state, 'a_files': original,
        'b_attachments': [p.name for p in other], 'after_confirmed_remove': repo.run_directories(removed)})


def test_missing_required_inputs_are_draft_only(tmp_path):
    missing = [str(tmp_path / 'absent.xml'), str(tmp_path / 'absent.yaml'), str(tmp_path / 'therm.dat')]
    config = {'datasets': [missing[0]], 'mechanisms': [{'id': 'gas', 'path': missing[1], 'thermo': missing[2]}]}
    draft = repo.save_revision(tmp_path, 'draft', config=config)
    project = repo.project_for_revision(draft)
    info = repo.revision_info(repo.open_revision(project))
    assert info['ready'] is False and info['portable'] is False
    assert set(info['missing_inputs']) == set(missing)
    state = {}
    assert open_project(tmp_path, state, project) == draft
    assert state['project_save_ready'] is False and '尚未就绪' in state['project_notice']
    assert repo.materialize_revision(draft, tmp_path / 'session').joinpath('draft.yaml').exists()
    with pytest.raises(ValueError, match='依赖缺失'):
        repo.save_revision(tmp_path, project=project, expected_revision=draft.name, config=config, portable=True)
    with pytest.raises(ValueError, match='必需依赖缺失'):
        repo.export_revision(project, tmp_path / 'export')
    assert repo.open_revision(project) == draft
    assert not (tmp_path / 'export').exists()


def test_archive_verifies_required_input_and_frozen_xml_bytes(tmp_path):
    session = new_session(tmp_path)
    run = _batch(session, 'success')
    original = tmp_path / 'removed.xml'
    manifest = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))
    manifest.update(config={'datasets': [str(original)]}, experiments=[{'id': 'a', 'path': str(original)}])
    _write(run / 'manifest.json', manifest)
    revision = repo.save_revision(tmp_path, 'frozen XML', run_output=run, portable=True)
    view = repo.materialize_revision(revision, tmp_path / 'view')
    data = json.loads((view / 'runs/main/manifest.json').read_text(encoding='utf-8'))
    assert Path(data['config']['datasets'][0]).read_bytes() == b'<experiment/>'


def test_save_rollback_on_lock_space_copy_and_reopen_failure(tmp_path, monkeypatch):
    original = repo.save_revision(tmp_path, 'transaction', config={'workers': 1})
    project = repo.project_for_revision(original)
    original_files = _hashes(original)

    def update():
        return repo.save_revision(tmp_path, project=project, expected_revision=original.name,
                                  config={'workers': 2}, replace_snapshot=True)

    lock = tmp_path / '.pyteck/state/project-locks/repository'
    with repo._project_lock(lock), pytest.raises(ValueError, match='其他保存任务'):
        update()
    with monkeypatch.context() as m:
        m.setattr(repo.shutil, 'disk_usage', lambda _: SimpleNamespace(free=0))
        with pytest.raises(ValueError, match='空间不足'):
            update()
    session = new_session(tmp_path)
    run = _batch(session, 'success')
    with monkeypatch.context() as m:
        real_copy = repo._copy_file

        def interrupted(source, target):
            if Path(source).suffix == '.h5':
                Path(target).write_bytes(b'partial')
                raise OSError('copy interrupted')
            return real_copy(source, target)

        m.setattr(repo, '_copy_file', interrupted)
        with pytest.raises(OSError, match='copy interrupted'):
            repo.save_revision(tmp_path, project=project, expected_revision=original.name, run_output=run)
    with monkeypatch.context() as m:
        real_write = repo.atomic_json

        def tamper_after_hash(path, data):
            real_write(path, data)
            if Path(path).name == 'revision.json':
                (path.parent / 'draft.yaml').write_bytes(b'workers: 3\n')

        m.setattr(repo, 'atomic_json', tamper_after_hash)
        with pytest.raises(ValueError, match='校验失败'):
            update()
    assert _hashes(repo.open_revision(project)) == original_files
    assert not list(project.glob('.saving-*'))
    assert list((project / 'revisions').iterdir()) == [original]


def _race(*actions):
    gate = threading.Barrier(len(actions))

    def invoke(action):
        gate.wait(timeout=10)
        try:
            return action()
        except ValueError as error:
            return error

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        futures = [pool.submit(invoke, action) for action in actions]
        results = [future.result(timeout=30) for future in futures]
    successes = [result for result in results if isinstance(result, Path)]
    failures = [result for result in results if isinstance(result, ValueError)]
    assert len(successes) == len(failures) == 1
    return failures[0]


def test_create_and_rename_compete_for_same_normalized_name(tmp_path):
    first = repo.save_revision(tmp_path, 'first', config={'workers': 1})
    project = repo.project_for_revision(first)
    error = _race(lambda: repo.save_revision(tmp_path, ' Target '),
                  lambda: repo.rename_project(tmp_path, project, 'ｔａｒｇｅｔ', expected_revision=first.name))
    assert '同名' in str(error)
    assert len([row for row in repo.list_projects(tmp_path) if row['name'].casefold() == 'target']) == 1


def test_two_renames_compete_and_winner_advances_logical_revision(tmp_path):
    first = repo.save_revision(tmp_path, 'first', config={})
    second = repo.save_revision(tmp_path, 'second', config={})
    error = _race(lambda: repo.rename_project(tmp_path, repo.project_for_revision(first), 'Target', expected_revision=first.name),
                  lambda: repo.rename_project(tmp_path, repo.project_for_revision(second), 'Target', expected_revision=second.name))
    assert '同名' in str(error)
    winner = next(row for row in repo.list_projects(tmp_path) if row['name'] == 'Target')
    assert winner['logical_revision'] == 'r000002' and winner['latest_revision'] == 'r000001'
    with pytest.raises(ValueError, match='其他视图更新'):
        repo.save_revision(tmp_path, project=winner['directory'], expected_revision=winner['latest_revision'], config={'workers': 2})
    latest = repo.save_revision(tmp_path, project=winner['directory'], expected_revision=winner['logical_revision'],
                                config={'workers': 2})
    assert latest.name == 'r000003'


def test_concurrent_writers_with_same_expected_revision(tmp_path):
    first = repo.save_revision(tmp_path, 'writers', config={'workers': 1})
    project = repo.project_for_revision(first)
    error = _race(*(lambda workers=workers: repo.save_revision(
        tmp_path, project=project, expected_revision=first.name,
        config={'workers': workers}) for workers in (2, 3)))
    assert '其他视图更新' in str(error)
    assert repo.open_revision(project).name == 'r000002'


@pytest.mark.parametrize('operation', ['materialize', 'export'])
def test_long_reader_pins_revision_through_concurrent_publish(tmp_path, monkeypatch, operation):
    first = repo.save_revision(tmp_path, 'reader', config={'workers': 1})
    project = repo.project_for_revision(first)
    entered = threading.Event()
    release = threading.Event()
    export = tmp_path / 'export'

    def block():
        entered.set()
        assert release.wait(10), 'Reader was not released'

    def progress(done, _total, _message):
        if done == 5:
            block()

    if operation == 'export':
        original_copy = repo._copy_tree
        writer = threading.current_thread()

        def copy(source, target, **kwargs):
            # The writer also copies first into its staging directory.
            if source == first and threading.current_thread() is not writer:
                assert target.parent.name == 'revisions'
                assert repo._READ_PINS[first] == 1
                block()
            return original_copy(source, target, **kwargs)

        monkeypatch.setattr(repo, '_copy_tree', copy)

    def reader():
        if operation == 'export':
            return repo.export_revision(project, export)
        return repo.materialize_revision(first, tmp_path / 'session', progress=progress)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(reader)
        try:
            assert entered.wait(10), 'Reader did not begin copying'
            latest = repo.save_revision(tmp_path, project=project, config={'workers': 2},
                                        expected_revision=first.name, replace_snapshot=True)
            assert first.exists()
            assert repo.open_revision(project) == latest
            assert json.loads((project / 'project.json').read_text(encoding='utf-8'))['cleanup_pending'] == [first.name]
        finally:
            release.set()
        output = future.result(10)
    if operation == 'export':
        output = repo.open_revision(output)
    assert (output / 'draft.yaml').read_text(encoding='utf-8').strip() == 'workers: 1'
    assert repo.save_revision(tmp_path, project=project, config={'workers': 2},
                              expected_revision=latest.name, replace_snapshot=True) == latest
    assert not first.exists()


def test_restore_copies_a_pinned_revision_and_preserves_legacy_inventory(tmp_path, monkeypatch):
    first = repo.save_revision(tmp_path, 'legacy', config={'workers': 1})
    project = repo.project_for_revision(first)
    legacy = repo.revision_info(first)
    for key in ('attachments', 'attachment_sources', 'file_sizes', 'ready', 'portable', 'missing_inputs', 'directory'):
        legacy.pop(key)
    _write(first / 'revision.json', legacy)
    meta = json.loads((project / 'project.json').read_text(encoding='utf-8'))
    meta.pop('logical_revision')
    _write(project / 'project.json', meta)
    assert repo.open_revision(project) == first
    second = repo.save_revision(tmp_path, project=project, expected_revision=first.name, config={'workers': 2})
    real_copy = repo._copy_tree

    def copy(source, target, **kwargs):
        assert source == first and repo._READ_PINS[first] == 1
        return real_copy(source, target, **kwargs)

    monkeypatch.setattr(repo, '_copy_tree', copy)
    restored = repo.restore_revision(tmp_path, project, first.name, expected_revision=second.name)
    assert repo._fingerprint(restored) == legacy['fingerprint']
    assert not repo._READ_PINS[first]



@pytest.mark.parametrize('exception', [PermissionError(13, 'WinError 5'), OSError(18, 'cross-device link')])
def test_snapshot_falls_back_when_hard_link_is_denied(tmp_path, monkeypatch, exception):
    run = _batch(new_session(tmp_path), 'partial')

    def denied(*args):
        raise exception

    monkeypatch.setattr(live_snapshot.os, 'link', denied)
    snapshot = live_snapshot.create_completed_snapshot(run, workspace=tmp_path)
    result = json.loads((snapshot / 'manifest.json').read_text(encoding='utf-8'))['results'][0]
    history = Path(result['history_path'])
    assert history.read_bytes() == (run / 'cache/a.h5').read_bytes()
    assert history.stat().st_nlink == 1
    assert not list(snapshot.rglob('*.link'))


@pytest.mark.parametrize('failure', ['truncated', 'interrupted'])
def test_snapshot_copy_failure_does_not_publish_or_change_old_generation(tmp_path, monkeypatch, failure):
    run = _batch(new_session(tmp_path), 'partial')
    first = live_snapshot.create_completed_snapshot(run, workspace=tmp_path)
    original = _hashes(first)
    receipt = run / 'cache/a.json'
    result = json.loads(receipt.read_text(encoding='utf-8'))
    result['predictions']['OH'] = 2.
    _write(receipt, result)

    real_copy = live_snapshot.shutil.copyfile

    def corrupt(source, target):
        if Path(target).suffix != '.h5':
            return real_copy(source, target)
        target.write_bytes(b'truncated')
        if failure == 'interrupted':
            raise OSError('snapshot copy interrupted')

    monkeypatch.setattr(live_snapshot.shutil, 'copyfile', corrupt)
    with pytest.raises((ValueError, OSError), match='snapshot copy'):
        live_snapshot.create_completed_snapshot(run, workspace=tmp_path)
    assert _hashes(first) == original
    assert list(first.parent.parent.iterdir()) == [first.parent]


def test_attachment_ids_are_explicit_idempotent_and_removal_wins(tmp_path):
    session = new_session(tmp_path)
    a = _batch(session, 'success')
    b = _batch(new_session(tmp_path), 'failed')
    state = {'session_workspace': str(session), 'config_text': '{}'}
    first = save_current_project(tmp_path, state, name='explicit', attachment_additions={'runs/A': a})
    assert save_current_project(tmp_path, state, attachment_additions={'runs/A': a}) == first
    with pytest.raises(ValueError, match='ID 已存在且内容不同'):
        save_current_project(tmp_path, state, attachment_additions={'runs/A': b})
    project = repo.project_for_revision(first)
    assert repo.open_revision(project) == first
    second = save_current_project(tmp_path, state, attachment_additions={'runs/A': a, 'runs/B': b},
                                  confirmed_removed=['runs/A'])
    assert repo.revision_info(second)['attachments'] == ['runs/B']
    assert save_current_project(tmp_path, state, confirmed_removed=['runs/A']) == second


def test_reused_output_path_does_not_replace_archived_batch(tmp_path):
    session = new_session(tmp_path)
    output = _batch(session, 'success')
    state = {'session_workspace': str(session), 'config_text': '{}', 'output': str(output)}
    prepare_latest_result_save(state)
    first = save_current_project(tmp_path, state, name='reuse path')
    original = _hashes(first / 'runs/main')
    manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    manifest.update(created_utc='new batch', status='completed')
    manifest['results'][0]['predictions']['OH'] = 3.
    _write(output / 'manifest.json', manifest)
    prepare_latest_result_save(state)
    second = save_current_project(tmp_path, state)
    assert _hashes(second / 'runs/main') == original
    assert len(repo.revision_info(second)['attachments']) == 2



def test_local_browsing_and_unregistered_output_do_not_attach_runs(tmp_path):
    session = new_session(tmp_path)
    state = {'session_workspace': str(session), 'config_text': 'workers: 1'}
    a = _batch(session, 'success')
    first = save_current_project(tmp_path, state, name='scope', attachment_additions={'runs/A': a})
    b = _batch(new_session(tmp_path), 'success')
    unregistered = session / 'runs/other'
    shutil.copytree(b, unregistered)
    state.update(loaded_output=str(unregistered), output=str(unregistered), config_text='workers: 2')
    second = save_current_project(tmp_path, state)
    assert second != first and repo.revision_info(second)['attachments'] == ['runs/A']


def test_snapshot_excludes_previous_batch_cache_receipts(tmp_path):
    from datetime import datetime, timezone
    import os

    run = _batch(new_session(tmp_path), 'partial')
    path = run / 'manifest.json'
    manifest = json.loads(path.read_text(encoding='utf-8'))
    manifest['created_utc'] = datetime.now(timezone.utc).isoformat()
    _write(path, manifest)
    os.utime(run / 'cache/a.json', (1, 1))
    with pytest.raises(live_snapshot.NoCommittedResults):
        live_snapshot.create_completed_snapshot(run, workspace=tmp_path)
