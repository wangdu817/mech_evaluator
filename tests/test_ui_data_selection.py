from pathlib import Path

from pyteck.respecth.ui_data_selection import (merge_visible_selection, normalized_paths,
    selection_from_editor_rows, editor_selection_from_changes)


def test_filtered_selection_preserves_hidden_and_normalizes_imports():
    assert merge_visible_selection(['outside.xml', 'a.xml'], ['a.xml', 'b.xml'], ['b.xml']) == ['outside.xml', 'b.xml']
    base = Path.cwd()
    absolute = str((base / 'external.xml').resolve())
    assert normalized_paths(['external.xml', absolute], base) == [absolute]


def test_editor_selection_matches_paths_after_reorder_and_preserves_hidden():
    previous = ['hidden.xml', 'same/a.xml']
    rows = [{'path': 'other/a.xml', '已选': True}, {'path': 'same/a.xml', '已选': False}]
    assert selection_from_editor_rows(previous, rows) == ['hidden.xml', 'other/a.xml']
    assert selection_from_editor_rows(previous, list(reversed(rows))) == ['hidden.xml', 'other/a.xml']


def test_editor_deltas_resolve_against_rendered_rows_and_only_edit_selection():
    original = [{'path': 'a.xml', '已选': True}, {'path': 'b.xml', '已选': False}]
    selected = editor_selection_from_changes(['hidden.xml', 'a.xml'], original,
        {'edited_rows': {0: {'已选': False, 'path': 'spoof.xml'}, '1': {'已选': True}}})
    assert selected == ['hidden.xml', 'b.xml']
    assert original[0]['已选'] is True


def test_editor_followup_uncheck_does_not_replay_old_edits():
    original = [{'path': 'a.xml', '已选': True}, {'path': 'b.xml', '已选': True}]
    assert editor_selection_from_changes(['hidden.xml', 'a.xml', 'b.xml'], original,
        {'edited_rows': {1: {'已选': False}}}) == ['hidden.xml', 'a.xml']
