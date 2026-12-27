"""Explicit macro-set composition, alongside the ordinary figure gallery."""
from pathlib import Path

import streamlit as st

from .ui_artifacts import preview_image
from .ui_figures import figure_titles
from .reporting import (macro_comparison_variables, macro_composite_candidates,
                        macro_set_catalog, macro_set_label)


def render_macro_composer(experiments, cases, config, generate):
    catalog = macro_set_catalog(experiments, cases, config)
    st.caption('默认每个 set 单独成图。合成图另行生成；共同工况只显示一次，颜色区分工况，线型区分机理。')
    if not catalog:
        st.info('当前数据选择中没有可合成的点火延迟或层流燃烧速度 set。')
        return
    mode = st.radio('组合方式', ['smart', 'free'], horizontal=True,
                    format_func=lambda value: {'smart': '智能筛选', 'free': '自由组合'}[value],
                    key='figure_composite_mode', persist_state='session')
    picks = [key for key in st.session_state.get('figure_composite_picks', []) if key in catalog]
    # Changing mode may leave an invalid draft. Keep its first set and let the
    # user choose the comparison variable again; saved definitions stay intact.
    if picks and any(key not in macro_composite_candidates(catalog, picks, mode) for key in picks):
        picks = picks[:1]
        st.info('已保留基准 set，请按当前组合方式重新选择后续 set。')
    st.session_state['figure_composite_picks'] = picks
    label = lambda key: macro_set_label(catalog[key])
    if picks:
        st.write(f'已选 {len(picks)} 个 set')
        for key in picks:
            with st.container(horizontal=True):
                st.write(label(key))
                if st.button('移除', key='remove_composite_set_' + key):
                    st.session_state['figure_composite_picks'] = [value for value in picks if value != key]
                    st.rerun()
    candidates = [key for key in macro_composite_candidates(catalog, picks, mode) if key not in picks]
    variables = macro_comparison_variables([catalog[key] for key in picks])
    if mode == 'smart':
        st.caption('先选基准 set，再选第二个 set。确定差异变量后，可批量加入同一变量的其他 set；差异按整个组合检查。')
    else:
        st.caption('可组合多个变化变量；候选 set 仍须具有相同的宏观量和扫描变量。')
    if candidates:
        bulk = bool(picks) and (mode == 'free' or len(variables) == 1)
        widget = 'figure_composite_more' if bulk else 'figure_composite_next'
        if bulk:
            st.session_state[widget] = [key for key in st.session_state.get(widget, []) if key in candidates]
            additions = st.multiselect('继续选择 set', candidates, format_func=label,
                                        key=widget, persist_state='session')
        else:
            if st.session_state.get(widget) not in candidates:
                st.session_state[widget] = None
            next_set = st.selectbox('选择基准 set' if not picks else '选择下一个 set', candidates,
                                    index=None, format_func=label, key=widget, persist_state='session')
            additions = [next_set] if next_set else []
        if st.button('加入组合', disabled=not additions, key='add_composite_sets'):
            st.session_state['figure_composite_picks'] = [*picks, *additions]
            st.rerun()
    elif picks:
        st.caption('当前组合没有更多符合条件的 set。')
    name = st.text_input('合成图名称', value='合成图', key='figure_composite_name', persist_state='session')
    definitions = list(st.session_state.get('figure_composites', []))
    if st.button('生成合成图', type='primary', disabled=len(picks) < 2,
                 key='generate_composite'):
        definition = {'name': name.strip() or '合成图', 'mode': mode, 'set_ids': picks}
        # Rebuilding the same selection updates its name rather than duplicating it.
        updated = [item for item in definitions if item['set_ids'] != picks] + [definition]
        if generate(updated, changed=definition):
            st.session_state['figure_composites'] = updated
            st.rerun()
    if definitions:
        st.write('已保存的合成图')
        for index, definition in enumerate(definitions):
            visible = all(key in catalog for key in definition['set_ids'])
            with st.container(horizontal=True):
                st.write(f"{definition['name']} · {len(definition['set_ids'])} set" +
                         ('' if visible else '（当前筛选未包含全部 set）'))
                if st.button('删除合成图', key=f'delete_composite_{index}'):
                    updated = definitions[:index] + definitions[index+1:]
                    if generate(updated, removed=definition):
                        st.session_state['figure_composites'] = updated
                        st.rerun()
        titles = figure_titles(config['output'])
        for path in sorted(Path(config['output']).glob('composite-*.png')):
            st.image(preview_image(path, max_side=1400), caption=titles.get(path.stem, path.name), width='stretch')
            st.download_button('下载合成图', lambda p=path: p.read_bytes(), path.name, 'image/png',
                               key='download_composite_' + path.stem, on_click='ignore')
            csv = path.with_suffix('.csv')
            if csv.exists():
                st.download_button('下载合成图 X、Y 数据', lambda p=csv: p.read_bytes(), csv.name,
                                   'text/csv', key='download_composite_data_' + path.stem, on_click='ignore')
