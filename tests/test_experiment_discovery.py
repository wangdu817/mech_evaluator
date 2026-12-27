from pathlib import Path

import pytest

from pyteck.respecth.reader import discover_experiments


def put(root, name):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('<experiment/>', encoding='utf-8')
    return path


def test_arbitrary_names_nested_and_direct_xml(tmp_path):
    paths = [put(tmp_path, name) for name in (
        'direct.xml', 'Li_2015/set1.xml', 'Shi_2018/mix/nested.XML',
        'pw/data.xml', 'exp1/old-layout.xml')]
    assert discover_experiments(tmp_path) == sorted(paths)
    assert discover_experiments(tmp_path / 'Li_2015') == [paths[1]]


def test_generated_archive_draft_and_project_files_excluded(tmp_path):
    keep = put(tmp_path, 'Li_2015/current.xml')
    for name in ('.respecth/archive/old.xml', '.respecth/references/reference.xml',
                 '.cache/frozen.xml', 'results/saved/frozen.xml',
                 'model_compare/sessions/one/views/r000001/dependencies/copy.xml',
                 'model_compare/projects/one/revisions/r000001/dependencies/copy.xml',
                 'archive/old.xml', 'backup_20261030/old.xml', '归档/old.xml',
                 'Li_2015/file.draft.xml', 'Li_2015/file.new.xml', '.hidden.xml',
                 'dependencies/copy.xml', 'prepared/copy.xml', 'tmp/copy.xml',
                 'temp_work/copy.xml', 'cache/copy.xml', 'Li_2015/file.tmp.xml',
                 'Li_2015/~draft.xml', 'Li_2015/tmp_copy.xml'):
        put(tmp_path, name)
    put(tmp_path, 'program/examples/demo.xml')
    (tmp_path / 'program/UPSTREAM.json').write_text('{}')
    put(tmp_path, 'saved/simulation/frozen.xml')
    (tmp_path / 'saved/project.json').write_text('{}')
    assert discover_experiments(tmp_path) == [keep]


def test_missing_or_file_path_is_reported(tmp_path):
    with pytest.raises(NotADirectoryError):
        discover_experiments(tmp_path / 'missing')
    with pytest.raises(NotADirectoryError):
        discover_experiments(put(tmp_path, 'one.xml'))


def data_page(workspace, library):
    import os
    from unittest.mock import patch
    import streamlit as st
    from pyteck.respecth.app import main
    st.session_state['workspace_root'] = workspace
    st.session_state['workspace_home_done'] = True
    st.session_state.setdefault('data_root', library)
    with patch.dict(os.environ, PYTECK_WORKSPACE=workspace):
        main()


def check_experiments_in_table(app, paths):
    """Send the data editor's browser payload through the real callback."""
    import json
    rows = app.session_state['dataset_editor_baseline_rows']
    key = app.session_state['dataset_editor_baseline_key']
    editor = next(table for table in app.dataframe if table.proto.id.endswith('-' + key))
    chosen = set(paths)
    states = app._tree.get_widget_states()
    states.widgets.add(id=editor.proto.id, string_value=json.dumps({'edited_rows': {
        index: {'已选': row['path'] in chosen} for index, row in enumerate(rows)},
        'added_rows': [], 'deleted_rows': []}))
    app._run(states)


def test_gui_lists_named_folders_and_shows_count(tmp_path):
    from streamlit.testing.v1 import AppTest
    library = tmp_path / 'literature_data'
    one = put(library, 'Li_2015/mix1.xml')
    two = put(library, 'pw/set/data.xml')
    put(library, '.respecth/archive/old.xml')
    app = AppTest.from_function(data_page, args=(str(tmp_path / 'workspace'), str(library)),
                                default_timeout=60).run()
    assert not app.exception
    assert {row['path'] for row in app.session_state['dataset_editor_baseline_rows']} == {str(one), str(two)}
    check_experiments_in_table(app, [str(one), str(two)])
    assert not app.exception
    assert any('已找到 2 份' in item.value for item in app.caption)
    assert set(app.session_state['input_datasets']) == {str(one), str(two)}


def test_renamed_session_and_direct_nested_scan_are_excluded(tmp_path):
    keep = put(tmp_path, 'experiments/real.xml')
    frozen = put(tmp_path, 'renamed-session/views/revision/dependencies/frozen.xml')
    (tmp_path/'renamed-session/session.json').write_text('{}',encoding='utf-8')
    assert discover_experiments(tmp_path) == [keep]
    assert discover_experiments(frozen.parent) == []


def selection_page(library, selected, project_view=''):
    import streamlit as st
    from pyteck.respecth.reader import discover_experiments
    from pyteck.respecth.ui_data_selection import render_experiment_selection
    st.session_state.setdefault('input_datasets', selected)
    if project_view:
        st.session_state.setdefault('opened_project_directory',project_view)
    render_experiment_selection(discover_experiments(library),library)


def test_stale_internal_selection_does_not_reintroduce_session_copies(tmp_path):
    from streamlit.testing.v1 import AppTest
    real = put(tmp_path,'literature/real.xml')
    stale = put(tmp_path,'model_compare/sessions/old/views/copy.xml')
    (tmp_path/'model_compare/sessions/old/session.json').write_text('{}')
    app = AppTest.from_function(selection_page,args=(str(tmp_path),[str(real),str(stale)]),default_timeout=30).run()
    assert not app.exception
    assert app.session_state['input_datasets'] == [str(real)]
    assert [row['path'] for row in app.session_state['dataset_editor_baseline_rows']] == [str(real)]


def test_explicit_project_frozen_inputs_restore_original_checkbox(tmp_path):
    from streamlit.testing.v1 import AppTest
    real = put(tmp_path,'literature/real.xml')
    view = tmp_path/'model_compare/sessions/current/views/r000001'
    frozen = put(view,'dependencies/frozen.xml')
    app = AppTest.from_function(selection_page,args=(str(tmp_path),[str(frozen)],str(view)),default_timeout=30).run()
    assert not app.exception
    assert app.session_state['input_datasets'] == [str(real)]
    assert {row['path'] for row in app.session_state['dataset_editor_baseline_rows']} == {str(real)}
    assert any('已选择 1 份 XML' in item.value for item in app.caption)


@pytest.mark.parametrize('folder', ['dependencies', 'prepared', '.cache', 'tmp_work', 'temp'])
def test_scanning_directly_inside_generated_folders_returns_nothing(tmp_path, folder):
    frozen = put(tmp_path, folder+'/nested/copy.xml')
    (tmp_path/folder/'.pyteck-development-cache.json').write_text('{}')
    assert discover_experiments(frozen.parent) == []


def test_inventory_hides_frozen_inputs_and_discards_stale_temporary_selection(tmp_path):
    from pyteck.respecth.ui_data_selection import experiment_selection_inventory
    real = put(tmp_path, 'literature/real.xml')
    view = tmp_path/'sessions/current/views/revision'
    frozen = put(view, 'dependencies/frozen.xml')
    stale = put(tmp_path, 'tmp/copy.xml')
    selected, paths, count = experiment_selection_inventory(
        [real, frozen, stale], [frozen, stale], tmp_path, view)
    assert selected == [str(real)]
    assert paths == [str(real)]
    assert count == 2


def test_frozen_without_unique_original_is_never_hidden_selection(tmp_path):
    from pyteck.respecth.ui_data_selection import experiment_selection_inventory
    real = put(tmp_path, 'literature/real.xml')
    duplicate = put(tmp_path, 'literature/duplicate.xml')
    view = tmp_path/'sessions/current/views/revision'
    frozen = put(view, 'dependencies/frozen.xml')
    for available in ([], [real, duplicate]):
        selected, _, _ = experiment_selection_inventory(available, [frozen], tmp_path, view)
        assert selected == []


def test_draft_selection_must_match_precheck_configuration(tmp_path):
    from pyteck.respecth.ui_data_selection import dataset_selection_matches_config
    real = put(tmp_path, 'literature/real.xml')
    frozen = put(tmp_path, 'sessions/current/dependencies/frozen.xml')
    state = dict(input_datasets=[str(real)], data_root=str(tmp_path))
    assert not dataset_selection_matches_config(state, dict(datasets=[str(real), str(frozen)]), tmp_path)
    assert dataset_selection_matches_config(state, dict(datasets=[str(real)]), tmp_path)
    state['input_datasets'] = [str(frozen)]
    assert not dataset_selection_matches_config(state, dict(datasets=[str(frozen)]), tmp_path)
    state['input_datasets'] = []
    assert not dataset_selection_matches_config(state, dict(datasets=[str(real)]), tmp_path)
    state['input_extra'] = 'literature/real.xml'
    assert dataset_selection_matches_config(state, dict(datasets=[str(real)]), tmp_path)


def test_numerical_setting_change_cannot_restore_old_checkbox_selection(tmp_path):
    import yaml
    from pyteck.respecth.ui_state import apply_config
    real = put(tmp_path, 'literature/real.xml')
    frozen = put(tmp_path, 'sessions/current/dependencies/frozen.xml')
    config = dict(datasets=[str(frozen)], mechanisms=[], workers=1)
    state = dict(config_text=yaml.safe_dump(config), input_datasets=[str(real)], workspace_root=str(tmp_path))
    apply_config(state, dict(config, workers=2))
    assert state['input_datasets'] == [str(real)]
    assert 'pending_input_datasets' not in state
    apply_config(state, dict(config, datasets=[str(real)]))
    assert state['pending_input_datasets'] == [str(real)]
