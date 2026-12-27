from pathlib import Path
from unittest.mock import patch
from streamlit.testing.v1 import AppTest


def legacy_grid_app(disabled=False):
    from pathlib import Path
    from unittest.mock import patch
    from pyteck.respecth.ui_task_controls import render_task_controls
    import streamlit as st
    def legacy_grid(data, root):
        st.caption('legacy grid invoked')
    with patch('pyteck.respecth.grid_controls.render_grid_controls',legacy_grid):
        render_task_controls({}, Path('.'), disabled=disabled)


def test_task_settings_support_two_argument_grid_renderer():
    app=AppTest.from_function(legacy_grid_app, default_timeout=30).run()
    assert not app.exception
    assert any(c.value=='legacy grid invoked' for c in app.caption)


def test_running_task_does_not_invoke_editable_grid_renderer():
    app=AppTest.from_function(legacy_grid_app,args=(True,),default_timeout=30).run()
    assert not app.exception
    assert not any(c.value=='legacy grid invoked' for c in app.caption)
    assert not app.number_input
