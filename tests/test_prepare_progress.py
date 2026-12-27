from pathlib import Path

from pyteck.respecth import runner
from pyteck.respecth.models import RunConfig


def test_precheck_reports_xml_mechanism_and_case_progress(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    config = RunConfig(
        [str(root / 'examples/respecth/synthetic-pfr.xml')],
        [{'id': 'test', 'path': str(root / 'examples/respecth/mechanisms/h2o2.yaml'),
          'phase': 'ohmech'}], str(tmp_path))
    monkeypatch.setattr(runner, 'project_root', lambda: tmp_path.parent)
    events = []
    experiments, cases, _ = runner.prepare_run(config, progress=lambda *event: events.append(event))
    assert experiments and cases
    assert events[0][0] == 0
    assert events[-1][0] == events[-1][1]
    assert [event[0] for event in events] == sorted(event[0] for event in events)
    assert any('XML' in event[2] for event in events)
    assert any('机理' in event[2] for event in events)
