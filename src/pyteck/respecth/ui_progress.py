"""Progress feedback for synchronous operations on the Streamlit script thread."""
from contextlib import contextmanager
import time


@contextmanager
def operation_progress(title):
    import streamlit as st
    started = time.monotonic()
    bar = st.progress(0.0, text=title)
    last_value = 0.0

    def update(completed, total, message):
        nonlocal last_value
        last_value = min(.99, max(last_value, completed / max(total, 1)))
        elapsed = time.monotonic() - started
        bar.progress(last_value, text=f'{message} · {completed}/{total} · 已用 {elapsed:.1f} 秒')

    try:
        yield update
    except Exception:
        bar.progress(last_value, text=f'{title}失败 · 已用 {time.monotonic()-started:.1f} 秒')
        raise
    else:
        bar.progress(1.0, text=f'{title}完成 · 用时 {time.monotonic()-started:.1f} 秒')
