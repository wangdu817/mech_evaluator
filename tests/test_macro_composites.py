from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import patch

from pyteck.respecth.reader import load_experiment
from pyteck.respecth import reporting


def real_sets():
    source = load_experiment(Path(__file__).parents[1] / 'examples/respecth/synthetic-ignition.xml')
    sets = []
    for index, pressure in enumerate([101325., 405300., 1823850.]):
        sets.append(replace(source, id=f'set{index}', path=f'pressure{index}.xml',
            groups=[replace(g, conditions=[replace(c, pressure=pressure) for c in g.conditions]) for g in source.groups],
            observations=[replace(s, id=f'{index}:{s.id}') for s in source.observations]))
    return sets


def test_composite_keeps_individuals_shared_conditions_legends_and_csv(tmp_path):
    experiments = real_sets()
    catalog = reporting.macro_set_catalog(experiments, [])
    options = {'output':str(tmp_path), 'formats':['svg'], 'macro_composites':[
        {'set_ids':list(catalog), 'mode':'smart', 'name':'Pressure comparison'}]}
    captured = {}
    original = reporting._save_figure
    def save(fig, directory, stem, config):
        captured[stem] = ([text.get_text() for text in fig.texts],
                          fig.axes[0].get_legend_handles_labels()[1])
        return original(fig, directory, stem, config)
    with patch.object(reporting, '_save_figure', side_effect=save):
        files = reporting.render_figures(experiments, {'cases':[], 'results':[]}, options)
    assert len(files) == len(catalog) + 1
    records = json.loads((tmp_path/'figure_sources.json').read_text())
    composite = next(record for record in records if record['composite'])
    text, labels = captured[composite['figure']]
    joined = '\n'.join(text)
    assert joined.count('Inlet composition') == 1 and 'P = ' not in joined
    assert any('1 atm' in label for label in labels)
    assert any('4 atm' in label for label in labels)
    assert any('18 atm' in label for label in labels)
    csv = (tmp_path / (composite['figure'] + '.csv')).read_text(encoding='utf-8-sig')
    assert all(Path(e.path).name in csv for e in experiments)
    individuals = {record['figure'] for record in records if not record['composite']}
    reporting.render_figures(experiments, {'cases':[], 'results':[]}, options)
    assert all((tmp_path/(stem+'.svg')).exists() for stem in individuals)
    # Removing a composition in an explicit full redraw also removes its exports.
    reporting.render_figures(experiments, {'cases':[], 'results':[]}, {**options, 'macro_composites':[]})
    assert not (tmp_path/(composite['figure']+'.svg')).exists()
    assert not (tmp_path/(composite['figure']+'.csv')).exists()
    assert all((tmp_path/(stem+'.svg')).exists() for stem in individuals)


def test_partial_composite_update_and_delete_never_touch_other_figures(tmp_path):
    experiments = real_sets()
    experiments.append(load_experiment(Path(__file__).parents[1]/'examples/respecth/synthetic-pfr.xml'))
    keys = list(reporting.macro_set_catalog(experiments, []))
    first = {'name':'first', 'set_ids':keys[:2]}
    second = {'name':'second', 'set_ids':keys[1:]}
    config = {'output':str(tmp_path), 'formats':['svg'], 'macro_composites':[first, second]}
    reporting.render_figures(experiments, {'cases':[], 'results':[]}, config)
    first_stem = 'composite-' + reporting.macro_composite_id(first)
    records_before = json.loads((tmp_path/'figure_sources.json').read_text())
    def untouched():
        return {path.name:(path.read_bytes(),path.stat().st_mtime_ns) for path in tmp_path.iterdir()
                if path.name != 'figure_sources.json' and
                (path.name.removesuffix('.points.json') if path.name.endswith('.points.json') else path.stem) != first_stem}
    before = untouched()
    events = []
    with patch.object(reporting, '_save_figure', wraps=reporting._save_figure) as save:
        generated = reporting.render_figures(experiments, {'cases':[], 'results':[]},
            {**config, 'macro_composites':[{**first,'name':'renamed'}], 'linewidth':3},
            scope='composites', progress=lambda *event:events.append(event))
    assert save.call_count == 1 and save.call_args.args[2] == first_stem
    assert len(generated) == 1 and events[-1][:2] == (1,1)
    assert untouched() == before
    records_after = json.loads((tmp_path/'figure_sources.json').read_text())
    assert [r for r in records_after if r['figure'] != first_stem] == [r for r in records_before if r['figure'] != first_stem]
    assert next(r for r in records_after if r['figure'] == first_stem)['name'] == 'renamed'
    reporting.remove_composite_figure(tmp_path, first)
    assert untouched() == before
    assert not (tmp_path/(first_stem+'.svg')).exists()
    assert not (tmp_path/(first_stem+'.csv')).exists()
    assert not (tmp_path/(first_stem+'.points.json')).exists()
    assert all(r['figure'] != first_stem for r in json.loads((tmp_path/'figure_sources.json').read_text()))


def test_composite_can_be_created_without_generating_individuals(tmp_path):
    experiments = real_sets()
    definition = {'set_ids':list(reporting.macro_set_catalog(experiments, []))}
    files = reporting.render_figures(experiments, {'cases':[], 'results':[]},
        {'output':str(tmp_path), 'formats':['svg'], 'macro_composites':[definition]}, scope='composites')
    assert len(files) == 1 and Path(files[0]).stem.startswith('composite-')
    assert not list(tmp_path.glob('ignition-*'))


def test_identical_conditions_use_source_names_and_composition_ids_survive_move(tmp_path):
    experiments = real_sets()[:2]
    experiments[1] = replace(experiments[1], groups=experiments[0].groups)
    catalog = reporting.macro_set_catalog(experiments, [])
    moved = [replace(e, path=str(tmp_path/Path(e.path).name)) for e in experiments]
    assert list(reporting.macro_set_catalog(moved, [])) == list(catalog)
    job = reporting.macro_figure_groups(experiments, [], {'macro_composites':[{'set_ids':list(catalog)}]})[-1]
    assert job['comparison_variables'] == []
    assert len({reporting._macro_condition_label(entry, []) for entry in job['entries']}) == 2


def test_composite_colors_track_conditions_and_styles_track_mechanisms(tmp_path):
    from pyteck.respecth.models import Mechanism, SimulationCase, CaseResult
    experiments = real_sets()[:2]
    mechanism_path = str(Path(__file__).parents[1] / 'examples/respecth/mechanisms/h2o2.yaml')
    mechanisms = [Mechanism(name, mechanism_path, '', '', {}, [], False) for name in ['modelA', 'modelB']]
    cases, results = [], []
    for experiment in experiments:
        series = experiment.observations[0]
        for point, condition in enumerate(experiment.groups[0].conditions):
            for mechanism in mechanisms:
                key = f'{experiment.id}:{point}:{mechanism.id}'
                target = {'key':series.id, 'group_id':series.group_id, 'point_indices':[point]}
                cases.append(SimulationCase(key, experiment.id, series.group_id, [point], 'ignition',
                                            condition, mechanism, {'ignition_type': experiment.ignition_type}, [target]))
                results.append(CaseResult(key, 'success', {series.id:series.y[point]}, validation={'passed':True}))
    catalog = reporting.macro_set_catalog(experiments, cases)
    captured = {}
    def save(fig, directory, stem, config):
        if stem.startswith('composite-'):
            captured.update({line.get_label():(line.get_color(), line.get_linestyle())
                             for line in fig.axes[0].lines if line.get_label().startswith('Predicted')})
        return []
    with patch.object(reporting, '_save_figure', side_effect=save):
        reporting.render_figures(experiments, {'cases':cases, 'results':results},
            {'output':str(tmp_path), 'macro_composites':[{'set_ids':list(catalog)}]})
    assert captured['Predicted (modelA) · 1 atm'][0] == captured['Predicted (modelB) · 1 atm'][0]
    assert captured['Predicted (modelA) · 1 atm'][0] != captured['Predicted (modelA) · 4 atm'][0]
    assert captured['Predicted (modelA) · 1 atm'][1] == captured['Predicted (modelA) · 4 atm'][1]
    assert captured['Predicted (modelA) · 1 atm'][1] != captured['Predicted (modelB) · 1 atm'][1]


def test_free_composition_reports_common_species_once():
    experiments = real_sets()[:2]
    feed = experiments[0].groups[0].conditions[0].composition
    keys = list(feed)
    assert len(keys) >= 2
    changed = dict(feed)
    delta = min(changed[keys[1]] / 2, .001)
    changed[keys[0]] += delta
    changed[keys[1]] -= delta
    experiments[1] = replace(experiments[1], groups=[replace(g,
        conditions=[replace(c, composition=changed) for c in g.conditions]) for g in experiments[1].groups])
    catalog = reporting.macro_set_catalog(experiments, [])
    job = reporting.macro_figure_groups(experiments, [], {'macro_composites':[{'set_ids':list(catalog), 'mode':'free'}]})[-1]
    annotation = reporting._macro_annotation(job)
    assert 'P = ' not in annotation
    shared = reporting._macro_shared_species(job)
    assert shared
    assert 'Inlet composition (shared components)' in annotation
    different = set(feed) - shared
    label = reporting._macro_condition_label(job['entries'][1], job['comparison_variables'], composition_species=different)
    assert all(f'X({name})' not in label for name in shared)
    assert all(f'X({name})' in label for name in different)


def composer_app(directory, source):
    from dataclasses import replace
    import streamlit as st
    import yaml
    from pathlib import Path
    from pyteck.respecth.reader import load_experiment
    from pyteck.respecth.ui_figures import render_saved_figures
    from pyteck.respecth.ui_composites import render_macro_composer
    experiment = load_experiment(source)
    experiments = [replace(experiment, id=f'set{i}', path=f'p{i}.xml',
        groups=[replace(g, conditions=[replace(c, pressure=p) for c in g.conditions]) for g in experiment.groups],
        observations=[replace(s, id=f'{i}:{s.id}') for s in experiment.observations])
        for i, p in enumerate([101325.,405300.,1823850.])]
    def generate(definitions, *, changed=None, removed=None):
        st.session_state['composite_action'] = {'changed':changed, 'removed':removed}
        Path(directory, 'figure.yaml').write_text(yaml.safe_dump({'macro_composites':definitions}), encoding='utf-8')
        return True
    def composer():
        render_macro_composer(experiments, [], {'output':directory}, generate)
    render_saved_figures(directory, composer=composer)


def test_composite_page_selects_filters_generates_and_persists(tmp_path):
    from streamlit.testing.v1 import AppTest
    import yaml
    source = str(Path(__file__).parents[1] / 'examples/respecth/synthetic-ignition.xml')
    app = AppTest.from_function(composer_app, args=(str(tmp_path), source), default_timeout=30).run()
    assert not app.exception
    app.radio(key='figure_display_mode').set_value('合成图').run()
    assert not app.exception
    first = app.selectbox(key='figure_composite_next')
    first.select_index(0).run()
    app.button(key='add_composite_sets').click().run()
    assert len(app.session_state['figure_composite_picks']) == 1
    app.selectbox(key='figure_composite_next').select_index(0).run()
    app.button(key='add_composite_sets').click().run()
    assert not app.exception
    assert len(app.session_state['figure_composite_picks']) == 2
    remaining = next(key for key in reporting.macro_set_catalog(real_sets(), [])
                     if key not in app.session_state['figure_composite_picks'])
    app.multiselect(key='figure_composite_more').set_value([remaining]).run()
    app.button(key='add_composite_sets').click().run()
    app.button(key='generate_composite').click().run()
    assert not app.exception
    assert app.session_state['composite_action']['changed'] is not None
    assert app.session_state['composite_action']['removed'] is None
    saved = yaml.safe_load((tmp_path/'figure.yaml').read_text(encoding='utf-8'))
    assert len(saved['macro_composites'][0]['set_ids']) == 3
    assert app.session_state['figure_composites'] == saved['macro_composites']
    app.radio(key='figure_display_mode').set_value('单张查看').run()
    app.radio(key='figure_display_mode').set_value('合成图').run()
    assert app.session_state['figure_composites'] == saved['macro_composites']
    app.button(key='delete_composite_0').click().run()
    assert not app.exception
    assert app.session_state['composite_action']['removed'] is not None
    assert yaml.safe_load((tmp_path/'figure.yaml').read_text(encoding='utf-8')) == {'macro_composites':[]}


def loading_app(directory):
    from pathlib import Path
    from unittest.mock import patch
    import streamlit as st
    from pyteck.respecth import ui_loading
    manifest = {'status':'completed', 'config':{'output':directory}, 'cases':[],
                'experiments':[], 'results':[]}
    st.session_state.setdefault('figure_composites', [{'set_ids':['stale']}])
    st.session_state.setdefault('figure_composite_picks', ['stale'])
    with patch.object(ui_loading, 'load_result_view', return_value=(Path(directory), (manifest, [], [], []))):
        if st.button('load'):
            ui_loading.load_results_into_session(directory)


def test_loading_restores_saved_composites_and_clears_other_source_draft(tmp_path):
    import yaml
    from streamlit.testing.v1 import AppTest
    definitions = [{'name':'Pressure', 'mode':'smart', 'set_ids':['set1','set2']}]
    (tmp_path/'figure.yaml').write_text(yaml.safe_dump({'macro_composites':definitions,
        'macro_layout':'subplots', 'max_sets_per_figure':3}), encoding='utf-8')
    app = AppTest.from_function(loading_app, args=(str(tmp_path),), default_timeout=30).run()
    app.button[0].click().run()
    assert not app.exception
    assert app.session_state['figure_composites'] == definitions
    assert app.session_state['figure_composite_picks'] == []
    extra = yaml.safe_load(app.session_state['figure_extra'])
    assert not {'macro_composites', 'macro_layout', 'max_sets_per_figure'} & set(extra)
