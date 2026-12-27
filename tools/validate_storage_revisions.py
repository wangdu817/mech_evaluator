"""Real Cantera/save/relocation smoke test in a brand-new isolated workspace.

The source data are synthetic software fixtures, not mechanism validation.
Never accepts a pre-existing work directory and never deletes user data.
"""
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
import argparse
import json
import os
import shutil

from pyteck.respecth.atomic_io import atomic_json
from pyteck.respecth.models import RunConfig, file_hash
from pyteck.respecth.project_storage import new_session, analysis_destination
from pyteck.respecth.project_repository import (save_revision, project_for_revision,
    open_revision, materialize_revision, revision_info)
from pyteck.respecth.runner import run_project, load_run
from pyteck.respecth.analysis_job import run_job
from pyteck.respecth.evaluation import evaluate_results
from pyteck.respecth.reporting import render_figures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workdir', required=True, help='New directory under .work-tests')
    parser.add_argument('--report', default=None)
    args = parser.parse_args()
    checkout = Path(__file__).resolve().parents[1]
    work = Path(args.workdir).resolve()
    if not work.is_relative_to(checkout / '.work-tests') or work.exists():
        raise ValueError('Use a NEW directory within checkout/.work-tests')
    work.mkdir(parents=True)
    original = work / 'original-workspace'
    original.mkdir()
    os.environ['PYTECK_WORKSPACE'] = str(original)
    source = original / 'inputs'
    source.mkdir()
    for name in ('synthetic-jsr.xml', 'mechanisms/h2o2.yaml'):
        destination = source / Path(name).name
        shutil.copy2(checkout / 'examples/respecth' / name, destination)
    session = new_session(original)
    config = RunConfig(datasets=[str(source / 'synthetic-jsr.xml')],
        mechanisms=[{'id': 'h2o2', 'path': str(source / 'h2o2.yaml')}],
        output=str(session / 'simulation'), solver={'verify': True}, workers=1,
        grid={'enabled': False}, figure={'formats': ['png']})
    run_project(config)
    manifest, experiments, cases, results = load_run(config.output)
    assert results and all(r.status == 'success' and r.validation.get('passed') for r in results)
    predictions = {r.case_id: dict(r.predictions) for r in results}
    before = {r.history_path: file_hash(r.history_path) for r in results}
    # Run one genuine chemical ROP calculation on a committed endpoint.
    case = max(cases, key=lambda c: c.condition.temperature)
    result = next(r for r in results if r.case_id == case.id)
    directory = analysis_destination(original, {'session_workspace': str(session)}, 'analysis', 'real-rop')
    directory.mkdir(parents=True)
    atomic_json(directory / 'job.json', {'case': asdict(case), 'result': asdict(result),
        'settings': {'species': 'H2O', 'row': 1, 'top_n': 8, 'rop': True, 'sensitivity': False},
        'source_run': config.output})
    report = run_job(directory / 'job.json')
    assert report['status'] == 'completed', report.get('reason')
    baseline_score = evaluate_results(experiments, results, {}, cases)
    render_figures(experiments, {'cases': cases, 'results': results},
                   {'output': str(Path(config.output) / 'figures'), 'formats': ['png']})
    first = save_revision(original, '真实求解存储验收', run_output=config.output,
                          analyses=[directory], config=config.to_dict())
    project = project_for_revision(first)
    frozen = revision_info(first)['fingerprint']
    second = save_revision(original, project=project, expected_revision=first.name,
                           config={**config.to_dict(), 'workers': 2})
    assert first != second and revision_info(first)['fingerprint'] == frozen
    relocated = work / '异地工作区'
    target = relocated / 'projects' / project.name
    shutil.copytree(project, target)
    # Rename, rather than delete, the original fixture workspace. No absolute
    # reference to its old location may succeed after this point.
    hidden = work / 'source-workspace-offline'
    original.rename(hidden)
    os.environ['PYTECK_WORKSPACE'] = str(relocated)
    relocated_session = new_session(relocated)
    view = materialize_revision(open_revision(target), relocated_session)
    moved_manifest, moved_exp, moved_cases, moved_results = load_run(view / 'runs/main')
    assert {r.case_id: r.predictions for r in moved_results} == predictions
    assert all(r.status == 'success' and r.validation.get('passed') for r in moved_results)
    score = evaluate_results(moved_exp, moved_results, {}, moved_cases)
    assert score == baseline_score
    render_figures(moved_exp, {'cases': moved_cases, 'results': moved_results},
                   {'output': str(view / 'redrawn'), 'formats': ['png']})
    saved_analysis = json.loads((view / 'analysis/000/report.json').read_text(encoding='utf-8'))
    assert saved_analysis['status'] == 'completed' and saved_analysis['rop']['rows']
    replay = analysis_destination(relocated, {'session_workspace': str(relocated_session)},
                                  'analysis', 'relocated-rop')
    replay.mkdir(parents=True)
    shutil.copy2(view / 'analysis/000/job.json', replay / 'job.json')
    replayed = run_job(replay / 'job.json')
    assert replayed['status'] == 'completed', replayed.get('reason')
    assert list((view / 'redrawn').glob('*.png'))
    assert all(file_hash(hidden / Path(p).relative_to(original)) == sha for p, sha in before.items())
    evidence = {'completed_utc': datetime.now(timezone.utc).isoformat(), 'status': 'passed',
        'workspace': str(work), 'fixture': 'synthetic-jsr.xml / h2o2.yaml',
        'verified_cases': len(results), 'real_rop': saved_analysis['status'],
        'revisions': [first.name, second.name], 'old_revision_unchanged': True,
        'original_workspace_unavailable': not original.exists(),
        'relocated_load_score_redraw': True, 'predictions_equal': True,
        'relocated_rop_recomputed_from_frozen_mechanism': replayed['status'] == 'completed',
        'source_history_bytes_unchanged': True, 'mocked_solver': False,
        'numerical_scope': 'Software storage smoke test; synthetic values do not validate a kinetic mechanism'}
    atomic_json(Path(args.report).resolve() if args.report else work / 'storage-revisions-validation.json', evidence)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
