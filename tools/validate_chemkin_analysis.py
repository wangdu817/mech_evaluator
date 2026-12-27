"""Opt-in real Chemkin analysis smoke validation; writes only new outputs."""
import json
from pathlib import Path
import tempfile

from pyteck.respecth.models import RunConfig
from pyteck.respecth.runner import prepare_run
from pyteck.respecth.solvers import simulate_case
from pyteck.respecth.analysis import compute_temperature_sensitivity


def main():
    root = Path(__file__).resolve().parents[1]
    directory = Path(tempfile.mkdtemp(prefix='native-analysis-', dir=root/'.cache'))
    examples = root/'examples/respecth'
    config = RunConfig(datasets=[str(examples/'synthetic-ignition.xml')],
        mechanisms=[{'id':'hydrogen', 'path':str(examples/'mechanisms/h2o2.yaml')}],
        output=str(directory/'simulation'), solver={'backend':'chemkin', 'verify':True},
        grid={'enabled':False}, workers=1)
    _, cases, _ = prepare_run(config)
    case = cases[0]
    result = simulate_case(case, config.output)
    assert result.status == 'success', result.reason
    time = float(next(iter(result.predictions.values())))
    from dataclasses import asdict
    (directory/'payload.json').write_text(json.dumps({'case':asdict(case), 'result':asdict(result),
        'reaction_indices':[0,1,2], 'target_key':'temperature_at_fixed_time',
        'reference_time':time, 'zero_floor':1e-20}),encoding='utf-8')
    data = compute_temperature_sensitivity(case, result, [0, 1, 2], time,
                                           directory=directory/'analysis')
    (directory/'sensitivity.json').write_text(json.dumps(data, indent=2), encoding='utf-8')
    print(json.dumps({'directory':str(directory), 'baseline':data['baseline'],
                      'method':data['method'], 'rows':data['rows']}))


if __name__ == '__main__':
    main()
