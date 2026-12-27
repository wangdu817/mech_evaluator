from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from pyteck.respecth.project_storage import (new_session, temporary_session_headers,
    temporary_sessions, session_project_id)


def test_headers_do_not_walk_results_or_measure_files(tmp_path):
    from pyteck.respecth.project_repository import save_revision
    first = new_session(tmp_path)
    second = new_session(tmp_path)
    data = first/'runs/main/cache/deep/result.h5'
    data.parent.mkdir(parents=True)
    data.write_bytes(b'not loaded')
    revision = save_revision(tmp_path, '当前研究', config={})
    project = revision.parent.parent
    session_project_id(first, project.name)
    with patch('pyteck.respecth.project_storage.files_under', side_effect=AssertionError('no content walk')):
        rows = temporary_session_headers(tmp_path)
    assert {row['directory'] for row in rows} == {str(first),str(second)}
    assert next(row for row in rows if row['directory'] == str(first))['name'] == '当前研究'
    assert all('bytes' not in row and 'components' not in row for row in rows)


def test_full_scan_is_limited_to_the_selected_session(tmp_path):
    from pyteck.respecth.cache_maintenance import files_under
    first, second = new_session(tmp_path), new_session(tmp_path)
    (first/'selected.bin').write_bytes(b'data')
    (second/'unrelated.bin').write_bytes(b'unrelated')
    seen = []
    def selected_only(path):
        seen.append(Path(path))
        assert Path(path).is_relative_to(first)
        return files_under(path)
    with patch('pyteck.respecth.project_storage.files_under', side_effect=selected_only):
        rows = temporary_sessions(tmp_path, selected=[str(first)])
    assert len(rows) == 1 and rows[0]['bytes'] > 0 and seen


def session_list_app(root):
    from pathlib import Path
    from unittest.mock import patch
    import streamlit as st
    from pyteck.respecth.ui_startup import render_startup_recovery
    with patch('pyteck.respecth.project_storage.files_under', side_effect=AssertionError('content scan during listing')), \
         patch('pyteck.respecth.session_maintenance.session_preview', side_effect=AssertionError('cleanup check during listing')), \
         patch('pyteck.respecth.runner.load_run', side_effect=AssertionError('load during listing')):
        render_startup_recovery(Path(root))


def test_selecting_a_row_only_changes_selection(tmp_path):
    sessions = [new_session(tmp_path),new_session(tmp_path)]
    app = AppTest.from_function(session_list_app,args=(str(tmp_path),),default_timeout=30).run()
    assert not app.exception
    app.selectbox(key='startup_recovery_choice').select(str(sessions[0])).run()
    assert not app.exception
    app.selectbox(key='startup_recovery_choice').select(str(sessions[1])).run()
    assert not app.exception
    assert all(session.exists() for session in sessions)
    assert 'loaded_run' not in app.session_state and 'session_workspace' not in app.session_state
