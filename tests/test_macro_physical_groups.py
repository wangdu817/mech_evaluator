"""Physical macro-curve grouping does not require any simulation."""
from types import SimpleNamespace as NS

import pytest

from pyteck.respecth.models import Condition, ObservationSeries
from pyteck.respecth.reporting import (macro_figure_groups, macro_set_catalog,
    macro_composite_candidates, macro_comparison_variables, _macro_condition_label)


def experiment(identity, scan='temperature', pressure=101325., kind='ignition', feeds=None):
    x = [900., 1000., 1100.] if scan == 'temperature' else [.7, 1., 1.3]
    feed = {'H2': .1, 'O2': .05, 'N2': .85}
    conditions = [Condition(scan, value, value if scan == 'temperature' else 300., pressure,
                            feeds[i] if feeds else feed) for i, value in enumerate(x)]
    series = ObservationSeries(identity+'-series', 'g1', 'p1', 'ignition delay', None,
        '', 's', '', '', scan, x, [.001]*3, [.001]*3, [0, 1, 2], [None]*3)
    return NS(id=identity, kind=kind, path=identity+'.xml', ignition_type={'target': 'temperature', 'type': 'd/dt max'},
              groups=[NS(id='g1', conditions=conditions)], observations=[series])


def test_idt_temperature_scan_keeps_temperatures_in_one_curve():
    jobs = macro_figure_groups([experiment('one')], [], {})
    assert len(jobs) == 1
    assert jobs[0]['entries'][0]['point_indices'] == [0, 1, 2]
    assert 'temperature' not in jobs[0]['fixed_conditions']


def test_pressure_composition_sets_stay_separate_until_explicitly_combined():
    one, two = experiment('one'), experiment('two', pressure=202650.)
    changed = experiment('three', feeds=[{'H2': .2, 'O2': .1, 'N2': .7}]*3)
    catalog = macro_set_catalog([one, two, changed], [])
    a, b, c = list(catalog)
    definition = {'set_ids': [a, b], 'mode': 'smart'}
    jobs = macro_figure_groups([one, two, changed], [], {'macro_composites': [definition]})
    assert len(jobs) == 4
    assert all(len(job['sets']) == 1 for job in jobs[:3])
    assert jobs[-1]['comparison_variables'] == ['pressure']
    assert [_macro_condition_label(e, ['pressure']) for e in jobs[-1]['entries']] == ['1 atm', '2 atm']
    assert c not in macro_composite_candidates(catalog, [a, b])
    # A pressure change inside a dataGroup must split points, not connect them.
    one.groups[0].conditions[-1].pressure = 202650.
    assert sorted(len(j['entries'][0]['point_indices']) for j in
                  macro_figure_groups([one], [], {})) == [1, 2]


def test_default_is_one_set_with_all_its_instruments_and_no_count_limit():
    experiments = [experiment(str(i)) for i in range(3)]
    assert len(macro_figure_groups(experiments, [], {})) == 3
    from dataclasses import replace
    experiments[0].observations.append(replace(experiments[0].observations[0], id='other-instrument'))
    catalog = macro_set_catalog(experiments, [])
    assert len(catalog) == 3 and len(next(iter(catalog.values()))['entries']) == 2
    jobs = macro_figure_groups(experiments, [], {'macro_composites':[{'set_ids':list(catalog)}]})
    assert len(jobs) == 4 and len(jobs[-1]['sets']) == 3
    many = [experiment(str(i)) for i in range(24)]
    catalog = macro_set_catalog(many, [])
    jobs = macro_figure_groups(many, [], {'macro_composites':[{'set_ids':list(catalog)}]})
    assert len(jobs) == 25 and len(jobs[-1]['sets']) == 24


def test_smart_filter_checks_entire_combination_and_free_mode_keeps_axis_compatible():
    base, pressure, temperature = experiment('base', scan='equivalence ratio'), experiment('p', scan='equivalence ratio', pressure=405300), experiment('t', scan='equivalence ratio')
    for c in temperature.groups[0].conditions:
        c.temperature = 400
    other_kind = experiment('flame', scan='equivalence ratio', kind='flame')
    other_scan = experiment('scan')
    catalog = macro_set_catalog([base, pressure, temperature, other_kind, other_scan], [])
    a, b, c, d, e = catalog
    assert b in macro_composite_candidates(catalog, [a])
    assert c in macro_composite_candidates(catalog, [a])
    assert c not in macro_composite_candidates(catalog, [a, b])
    assert c in macro_composite_candidates(catalog, [a, b], 'free')
    assert d not in macro_composite_candidates(catalog, [a], 'free')
    assert e not in macro_composite_candidates(catalog, [a], 'free')
    assert set(macro_comparison_variables([catalog[a], catalog[b], catalog[c]])) == {'pressure', 'temperature'}
    for mode in ['smart', 'free']:
        with pytest.raises(ValueError):
            macro_figure_groups([base, other_kind], [], {'macro_composites':[{'set_ids':[a,d], 'mode':mode}]})
    with pytest.raises(ValueError):
        macro_figure_groups([base, pressure, temperature], [], {'macro_composites':[{'set_ids':[a,b,c]}]})
    composite = macro_figure_groups([base, pressure, temperature], [], {'macro_composites':[{'set_ids':[a,b,c], 'mode':'free'}]})[-1]
    assert set(_macro_condition_label(composite['entries'][1], composite['comparison_variables']).split(', ')) == {'300 K', '4 atm'}


def test_phi_scan_keeps_dependent_feed_variation_but_not_inlet_temperature_changes():
    feeds = [{'H2': h, 'O2': .1, 'N2': .9-h} for h in [.1, .15, .2]]
    flame = experiment('flame', 'equivalence ratio', kind='flame', feeds=feeds)
    jobs = macro_figure_groups([flame], [], {})
    assert len(jobs) == 1 and len(jobs[0]['composition_trajectory']) == 3
    flame.groups[0].conditions[-1].temperature = 400.
    assert len(macro_figure_groups([flame], [], {})) == 2


def test_phi_instruments_with_different_sampling_stay_in_the_same_set():
    from dataclasses import replace
    feeds = [{'H2': h, 'O2': .1, 'N2': .9-h} for h in [.1, .15, .2]]
    flame = experiment('flame', 'equivalence ratio', kind='flame', feeds=feeds)
    series = flame.observations[0]
    flame.observations.append(replace(series, id='other-instrument',
        **{name:[getattr(series, name)[i] for i in [0,2]]
           for name in ['x','y','raw_values','uncertainty','point_indices']}))
    jobs = macro_figure_groups([flame], [], {})
    assert len(jobs) == 1 and len(jobs[0]['entries']) == 2
    assert len(jobs[0]['composition_trajectory']) == 3


def test_real_shi_pressure_sets_group_by_mixture():
    from pathlib import Path
    from pyteck.respecth.reader import load_experiment
    directory = Path(__file__).resolve().parents[2] / 'literature_data/Shi_2018'
    if not directory.exists():
        pytest.skip("Local Shi dataset unavailable")
    experiments = [load_experiment(directory/f"Shi_2018_Phi{phi}_P{pressure}.xml")
                   for phi in ("0p5", "2") for pressure in (4, 8, 18)]
    catalog = macro_set_catalog(experiments, [])
    keys = list(catalog)
    jobs = macro_figure_groups(experiments, [], {'macro_composites': [{'set_ids':keys[:3]}, {'set_ids':keys[3:]}]})
    assert len(jobs) == 8
    assert all(len(job['sets']) == 3 for job in jobs[-2:])
