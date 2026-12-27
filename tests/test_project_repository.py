"""Data-loss and portability contracts for immutable project revisions."""
import json
from pathlib import Path
import shutil
from unittest.mock import patch

import pytest

from pyteck.respecth import project_repository as repo


def source_fixture(root):
    run = root / 'source/run'
    run.mkdir(parents=True)
    (run / 'cache').mkdir()
    history = run / 'cache/case.h5'
    history.write_bytes(b'committed-history')
    mechanism = root / 'source/chem.yaml'
    mechanism.write_text('phases: []', encoding='utf-8')
    xml = root / 'source/data.xml'
    xml.write_text('<experiment/>', encoding='utf-8')
    config = {'datasets': [str(xml)], 'mechanisms': [{'id': 'gas', 'path': str(mechanism)}]}
    (run / 'manifest.json').write_text(json.dumps({
        'status': 'completed', 'config': config,
        'cases': [{'mechanism': {'id': 'gas', 'path': str(mechanism), 'sha256': 'frozen'}}],
        'results': [{'history_path': str(history)}]}), encoding='utf-8')
    analysis = root / 'source/analysis'
    analysis.mkdir()
    matrix = analysis / 'matrix.h5'
    matrix.write_bytes(b'matrix')
    (analysis / 'report.json').write_text(json.dumps({'status': 'completed',
        'sensitivity': {'all_species_path': str(matrix)}}), encoding='utf-8')
    return run, analysis, config


def test_repeated_dependencies_are_hashed_and_copied_once(tmp_path):
    from pyteck.respecth import models
    source = tmp_path / 'chem.yaml'
    source.write_text('phases: []', encoding='utf-8')
    staging = tmp_path / 'staging'
    staging.mkdir()
    record = {'cases': [{'mechanism': {'path': str(source), 'sha256': 'frozen'}}] * 1650}
    (staging / 'manifest.json').write_text(json.dumps(record), encoding='utf-8')
    (staging / 'other.json').write_text(json.dumps(record), encoding='utf-8')
    mapping = []
    with patch.object(models, 'file_hash', wraps=models.file_hash) as hashed, \
            patch.object(repo, '_copy_file', wraps=repo._copy_file) as copied:
        repo._bundle_dependencies(staging, mapping)
    assert hashed.call_count == 1
    assert copied.call_count == 1
    assert len(mapping) == 1
    repo._rewrite_files(staging, mapping)
    revised = json.loads((staging / 'manifest.json').read_text(encoding='utf-8'))
    assert all(case['mechanism']['path'] == mapping[0][1] for case in revised['cases'])


def test_save_progress_reports_stages_until_commit(tmp_path):
    run, _, config = source_fixture(tmp_path)
    events = []
    path = repo.save_revision(tmp_path, 'progress', run_output=run, config=config,
                              progress=lambda *event: events.append(event))
    assert repo.open_revision(repo.project_for_revision(path)) == path
    assert events[0][0] == 0 and events[-1][:2] == (7, 7)
    assert [event[0] for event in events] == list(range(8))


def test_materialize_progress_tracks_copy_and_settings(tmp_path):
    run, _, config = source_fixture(tmp_path)
    revision = repo.save_revision(tmp_path, 'load-progress', run_output=run, config=config)
    events = []
    view = repo.materialize_revision(revision, tmp_path/'session', progress=lambda *event:events.append(event))
    assert (view/'runs/main/manifest.json').is_file()
    assert events[0][:2] == (0,100) and events[-1][:2] == (100,100)
    assert [event[0] for event in events] == sorted(event[0] for event in events)
    assert any('载入项目文件' in event[2] for event in events)
    assert any('恢复项目路径' in event[2] for event in events)


def test_save_update_noop_inheritance_and_conflict(tmp_path):
    run, analysis, config = source_fixture(tmp_path)
    first = repo.save_revision(tmp_path, '甲胺', run_output=run, analyses=[analysis], config=config)
    project = repo.project_for_revision(first)
    frozen = repo._fingerprint(first)
    same = repo.save_revision(tmp_path, project=project, expected_revision='r000001', config=config)
    assert same == first
    second = repo.save_revision(tmp_path, project=project, expected_revision='r000001',
                                config={**config, 'workers': 2})
    assert second.name == 'r000002'
    assert (second / 'analysis/000/report.json').is_file()
    assert repo._fingerprint(first) == frozen
    with pytest.raises(ValueError, match='其他视图更新'):
        repo.save_revision(tmp_path, project=project, expected_revision='r000001', config={})
    assert repo.open_revision(project) == second


def test_portable_project_dependencies_survive_source_and_original_removal(tmp_path):
    run, analysis, config = source_fixture(tmp_path)
    revision = repo.save_revision(tmp_path, 'portable', run_output=run, analyses=[analysis], config=config)
    project = repo.project_for_revision(revision)
    moved = tmp_path / '异地工作区/projects/copy'
    shutil.copytree(project, moved)
    shutil.rmtree(tmp_path / 'source')
    shutil.rmtree(project)
    revision = repo.open_revision(moved)
    view = repo.materialize_revision(revision, tmp_path / '异地工作区/sessions/new')
    manifest = json.loads((view / 'runs/main/manifest.json').read_text(encoding='utf-8'))
    assert Path(manifest['results'][0]['history_path']).read_bytes() == b'committed-history'
    assert Path(manifest['cases'][0]['mechanism']['path']).read_text() == 'phases: []'
    assert Path(manifest['config']['datasets'][0]).read_text() == '<experiment/>'
    assert repo._fingerprint(revision) == repo.revision_info(revision)['fingerprint']


def test_missing_dependency_and_pointer_failure_leave_previous_revision(tmp_path):
    run, analysis, config = source_fixture(tmp_path)
    first = repo.save_revision(tmp_path, 'safe', run_output=run, config=config)
    project = repo.project_for_revision(first)
    (run / 'cache/case.h5').unlink()
    with pytest.raises(ValueError, match='依赖缺失'):
        repo.save_revision(tmp_path, project=project, run_output=run)
    assert repo.open_revision(project) == first
    real = repo.atomic_json
    def fail_pointer(path, value):
        if Path(path).name == 'project.json':
            raise OSError('disk full')
        return real(path, value)
    with patch.object(repo, 'atomic_json', side_effect=fail_pointer):
        with pytest.raises(OSError, match='disk full'):
            repo.save_revision(tmp_path, project=project, config={'workers': 9})
    assert repo.open_revision(project) == first
    assert not (project / 'revisions/r000002').exists()


def test_multiple_runs_restore_and_name_identity(tmp_path):
    run, _, config = source_fixture(tmp_path)
    other = tmp_path / 'other'
    shutil.copytree(run, other)
    first = repo.save_revision(tmp_path, 'multi', runs=[{'id': 'one', 'path': run},
        {'id': 'two', 'path': other}], config=config)
    project = repo.project_for_revision(first)
    assert len(repo.run_directories(first)) == 2
    second = repo.save_revision(tmp_path, project=project, config={'workers': 2})
    third = repo.restore_revision(tmp_path, project, first.name, expected_revision=second.name)
    assert third.name == 'r000003'
    assert repo._fingerprint(third) == repo._fingerprint(first)
    repo.rename_project(tmp_path, project, '新名称')
    assert repo.list_projects(tmp_path)[0]['project_id'] == project.name
    assert repo.list_projects(tmp_path)[0]['name'] == '新名称'


def test_lock_and_component_escape_are_rejected(tmp_path):
    run, _, _ = source_fixture(tmp_path)
    with pytest.raises(ValueError, match='组件ID非法'):
        repo.save_revision(tmp_path, 'bad', runs=[{'id': '../escape', 'path': run}])
    with repo._project_lock(tmp_path / 'lock'):
        with pytest.raises(ValueError, match='其他保存任务'):
            with repo._project_lock(tmp_path / 'lock'):
                pass


def test_integrity_error_prevents_open(tmp_path):
    run, _, config = source_fixture(tmp_path)
    revision = repo.save_revision(tmp_path, 'integrity', run_output=run, config=config)
    (revision / 'draft.yaml').write_text('tampered: true')
    with pytest.raises(ValueError, match='校验失败'):
        repo.open_revision(repo.project_for_revision(revision))


def test_overlay_and_explicit_component_removal(tmp_path):
    run, analysis, config = source_fixture(tmp_path)
    work = tmp_path / 'work'
    work.mkdir()
    (work / 'scoring.yaml').write_text('weight: 7')
    (work / 'figures').mkdir()
    (work / 'figures/view.svg').write_text('<svg/>')
    first = repo.save_revision(tmp_path, 'overlay', run_output=run, analyses=[analysis],
                               postprocessing=work, config=config)
    assert (first / 'runs/main/scoring.yaml').is_file()
    assert (first / 'runs/main/figures/view.svg').is_file()
    second = repo.save_revision(tmp_path, project=repo.project_for_revision(first),
                                remove_components=['analysis'])
    assert not (second / 'analysis').exists()
    assert (first / 'analysis').exists()


def test_space_failure_and_duplicate_name_are_non_destructive(tmp_path):
    run, _, config = source_fixture(tmp_path)
    with patch.object(repo.shutil, 'disk_usage', return_value=type('Disk', (), {'free': 0})()):
        with pytest.raises(ValueError, match='空间不足'):
            repo.save_revision(tmp_path, 'full', run_output=run, config=config)
    assert not repo.list_projects(tmp_path)
    repo.save_revision(tmp_path, 'same', config={})
    with pytest.raises(ValueError, match='同名'):
        repo.save_revision(tmp_path, 'same', config={})


def test_crash_orphan_is_not_opened_or_overwritten(tmp_path):
    first = repo.save_revision(tmp_path, 'crash', config={'workers': 1})
    project = repo.project_for_revision(first)
    orphan = project / 'revisions/r000002'
    shutil.copytree(first, orphan)
    with pytest.raises(ValueError, match='尚未完成发布'):
        repo.open_revision(project, 'r000002')
    assert repo.incomplete_transactions(tmp_path)[0]['kind'] == 'unpublished-revision'
    next_revision = repo.save_revision(tmp_path, project=project, config={'workers': 3})
    assert next_revision.name == 'r000003' and orphan.exists()


def test_unselected_figures_inherit_old_bytes_even_if_source_overwrites_same_name(tmp_path):
    run, _, config = source_fixture(tmp_path)
    (run / 'figures').mkdir()
    (run / 'figures/curve.svg').write_text('old figure')
    first = repo.save_revision(tmp_path, 'figures', run_output=run, config=config)
    (run / 'figures/curve.svg').write_text('new figure')
    (run / 'figures/new.svg').write_text('unselected new figure')
    second = repo.save_revision(tmp_path, project=repo.project_for_revision(first),
                                run_output=run, include_figures=False,
                                config={**config, 'workers': 2})
    assert (second / 'runs/main/figures/curve.svg').read_text() == 'old figure'
    assert not (second / 'runs/main/figures/new.svg').exists()
