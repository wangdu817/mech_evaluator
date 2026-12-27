from dataclasses import replace
from pathlib import Path

import pytest

from pyteck.respecth.reader import load_experiment
from pyteck.respecth.reporting import (macro_set_catalog, macro_figure_groups,
    macro_comparison_variables, _macro_condition_label, _macro_annotation, macro_set_label)


def sets_with_feeds(feeds):
    original = load_experiment(Path(__file__).parents[1]/'examples/respecth/synthetic-ignition.xml')
    return [replace(original, id=f'mix{index}', path=f'mixture{index}.xml',
        groups=[replace(group, conditions=[replace(condition, composition=feed) for condition in group.conditions]) for group in original.groups],
        observations=[replace(series, id=f'{index}:{series.id}') for series in original.observations])
        for index, feed in enumerate(feeds)]


@pytest.mark.parametrize('feeds,phis', [
    ([{'H2':h, 'O2':.1, 'AR':.9-h} for h in [.1,.2,.3]], [.5,1.,1.5]),
    ([{'H2':.1, 'O2':o, 'AR':.9-o} for o in [.05,.1,.2]], [1.,.5,.25])])
def test_fixed_oxygen_or_fuel_uses_phi_in_composite_legend(feeds, phis):
    experiments = sets_with_feeds(feeds)
    catalog = macro_set_catalog(experiments, [])
    assert macro_comparison_variables(list(catalog.values())) == ['equivalence_ratio']
    assert [job['mixture']['phi'] for job in catalog.values()] == pytest.approx(phis)
    assert all('φ=' in macro_set_label(job) for job in catalog.values())
    composite = macro_figure_groups(experiments, [], {'macro_composites':[{'set_ids':list(catalog)}]})[-1]
    labels = [_macro_condition_label(entry, composite['comparison_variables']) for entry in composite['entries']]
    assert labels == [f'φ={phi:g}' for phi in phis]
    annotation = _macro_annotation(composite)
    assert 'φ = ' not in annotation
    assert annotation.count('Inlet composition') <= 1
    assert 'H2' in annotation and 'AR' in annotation


@pytest.mark.parametrize('feeds', [
    [{'H2':.1,'O2':.1,'N2':.8}, {'CH4':.1,'O2':.1,'N2':.8}],
    [{'H2':.1,'O2':.1,'N2':.8}, {'H2':.2,'O2':.1,'AR':.7}],
    [{'H2':.1,'O2':.1,'N2':.8}, {'H2':.2,'O2':.15,'N2':.65}],
    [{'H2':.1,'NO2':.1,'N2':.8}, {'H2':.2,'NO2':.1,'N2':.7}],
])
def test_phi_does_not_hide_fuel_blend_diluent_or_multiple_concentration_changes(feeds):
    catalog = macro_set_catalog(sets_with_feeds(feeds), [])
    assert macro_comparison_variables(list(catalog.values())) == ['composition']


def test_mechanism_aliases_are_used_for_phi_and_fuel_identity():
    from pyteck.respecth.models import Condition, Mechanism
    from pyteck.respecth.inlet_properties import inlet_mixture_signature
    mechanism = Mechanism('h2', str(Path(__file__).parents[1]/'examples/respecth/mechanisms/h2o2.yaml'),
        '', '', {'hydrogen':'H2', 'oxygen':'O2', 'argon':'AR'}, [], False)
    condition = Condition('temperature', 1000, 1000, 101325,
                          {'hydrogen':.2, 'oxygen':.1, 'argon':.7})
    mixture = inlet_mixture_signature(condition, mechanism)
    assert mixture['phi'] == pytest.approx(1.)
    assert mixture['fuel_blend'] == {'H2':1.}


def test_rendered_phi_composite_legends_have_no_source_or_raw_mixture(tmp_path):
    from unittest.mock import patch
    from pyteck.respecth import reporting
    experiments = sets_with_feeds([{'H2':h,'O2':.1,'AR':.9-h} for h in [.1,.2]])
    catalog = macro_set_catalog(experiments, [])
    captured = {}
    def save(fig, directory, stem, config):
        captured[stem] = fig.axes[0].get_legend_handles_labels()[1]
        return []
    with patch.object(reporting, '_save_figure', side_effect=save):
        reporting.render_figures(experiments, {'cases':[], 'results':[]},
            {'output':str(tmp_path), 'macro_composites':[{'set_ids':list(catalog)}]})
    composite = next(labels for stem, labels in captured.items() if stem.startswith('composite-'))
    assert set(composite) == {'Exp. · φ=0.5', 'Exp. · φ=1'}
    assert all(labels == ['Exp.'] for stem, labels in captured.items() if not stem.startswith('composite-'))
