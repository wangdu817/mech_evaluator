"""Presentation data, kept independent of simulation and cache identity."""
from pathlib import Path
from collections import Counter


def scope_summary(manifest, configured, selected):
    from os.path import normcase
    from .models import file_hash

    actual = {c['mechanism']['id'] for c in manifest['cases']}
    loaded = {normcase(str(Path(e['path']).resolve())): e for e in manifest['experiments']}
    known = configured is not None and selected is not None
    missing_xml, extra_xml = [], []
    if known:
        paths = (str(Path(value).resolve()) for value in configured.get('datasets', ()))
        requested = {normcase(path): path for path in paths}
        extra = {key: value for key, value in loaded.items() if key not in requested}
        by_experiment_id = {item.get('id'): key for key, item in extra.items() if item.get('id')}
        for key, path in requested.items():
            if key in loaded:
                continue
            # Materialization gives the archived and current copies different
            # roots. The reader's experiment ID includes both bytes and stem.
            try:
                identity = f'{file_hash(path)[:16]}-{Path(path).stem}' if by_experiment_id else None
            except OSError:
                identity = None
            if identity in by_experiment_id:
                extra.pop(by_experiment_id.pop(identity))
            else:
                missing_xml.append(path)
        extra_xml = [str(Path(item['path']).resolve()) for item in extra.values()]
    selected = set(selected) if known else actual
    return {'mechanisms': sorted(actual), 'xml_count': len(loaded),
            'missing_xml': sorted(missing_xml), 'extra_xml': sorted(extra_xml),
            'missing_mechanisms': sorted(selected - actual), 'extra_mechanisms': sorted(actual - selected),
            'same_scope': known and actual == selected and not missing_xml and not extra_xml}


def score_chart_rows(evaluation):
    coverage = [{'机理': r['mechanism'], '评分覆盖率 (%)': r['coverage']*100}
                for r in evaluation['formal']['mechanisms']]
    scores = [{'机理': r['mechanism'], '扩展组合指标（越低越好）': r['score']}
              for r in evaluation['common_success']['mechanisms']
              if r['score'] is not None]
    kinds = {'pfr': '管式反应器 · NRMSE²', 'jsr': 'JSR · NRMSE²',
             'ignition': '点火延迟 · E', 'flame': '火焰速度 · NRMSE²'}
    types = [{'机理': r['mechanism'], '实验类型': kinds.get(k, k), '类型误差（越低越好）': value}
             for r in evaluation['common_success']['mechanisms'] if r['score'] is not None
             for k, value in r['type_contributions'].items()]
    return coverage, scores, types


def case_status_rows(manifest):
    completed = {r['case_id']: r['status'] for r in manifest.get('results', [])}
    counts = Counter((c['mechanism']['id'], completed.get(c['id'], 'pending')) for c in manifest['cases'])
    labels = {'success': '计算成功', 'invalid_input': '输入不完整',
              'solver_failed': '求解失败', 'unverified': '结果需检查',
              'cancelled': '已取消', 'skipped': '已跳过', 'no_ignition': '未点火',
              'unsupported': '不支持', 'pending': '待完成'}
    return [{'机理': mechanism, '状态': labels.get(status, status), '工况数': n}
            for (mechanism, status), n in sorted(counts.items())]
