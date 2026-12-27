"""Bounded single-image and paged previews of already generated figures."""
from pathlib import Path
import json
import streamlit as st
from .ui_artifacts import preview_image


def figure_titles(directory):
    try:
        records = json.loads((Path(directory) / 'figure_sources.json').read_text(encoding='utf-8'))
        titles = {}
        for record in records:
            names = record.get('dataset_names', [])
            if not names:
                sources = record.get('sources') or ([record['source']] if record.get('source') else [])
                names = list(dict.fromkeys(Path(source).stem for source in sources))
            if not names:
                # Earlier macro metadata stored the reader's content-hash/name
                # identity; the original dataset stem follows the first dash.
                names = list(dict.fromkeys(key[0].split('-', 1)[-1] for key in record.get('sets', [])))
            label = ' + '.join(names) or record.get('name')
            if label:
                if record.get('composite') or record.get('name') and names:
                    label += ' · ' + (record.get('name') or '合成图')
                titles[record['figure']] = label
        counts = {label:list(titles.values()).count(label) for label in set(titles.values())}
        seen = {}
        for key, label in titles.items():
            if counts[label] > 1:
                seen[label] = seen.get(label, 0) + 1
                titles[key] = f'{label}（第 {seen[label]} 图）'
        return titles
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def render_saved_figures(directory, *, composer=None):
    images = sorted(Path(directory).glob('*.png'))
    if not images and composer is None:
        st.info('暂无已保存图表。选择数据集后点击“更新图表”。')
        return
    st.subheader(f'已生成图表（共 {len(images)} 张）')
    identity = str(Path(directory).resolve())
    if st.session_state.get('figure_gallery_source') != identity:
        # A result batch is normally reviewed as a complete gallery.  Paging
        # and single-image inspection remain available as explicit choices.
        st.session_state.update(figure_gallery_source=identity, figure_gallery_page=1,
                                figure_display_mode='单张查看', figure_gallery_columns=1)
        st.session_state.pop('figure_preview_file', None)
    modes = ['全部图表', '单张查看', '缩略图分页'] + (['合成图'] if composer is not None else [])
    if st.session_state.get('figure_display_mode') not in modes:
        st.session_state['figure_display_mode'] = '单张查看'
    mode = st.radio('图表展示方式', modes, horizontal=True,
                    key='figure_display_mode', persist_state='session')
    if mode == '合成图':
        composer()
        return
    if not images:
        st.info('暂无已保存图表。选择数据集后点击“更新图表”。')
        return
    titles = figure_titles(directory)
    title = lambda path: titles.get(path.stem, path.name)
    if mode == '单张查看':
        if isinstance(st.session_state.get('figure_preview_file'), str):
            st.session_state['figure_preview_file'] = Path(st.session_state['figure_preview_file'])
        if st.session_state.get('figure_preview_file') not in images:
            st.session_state['figure_preview_file'] = images[0]
        selected = st.selectbox('选择已保存图表', images, format_func=title,
                                key='figure_preview_file', persist_state='session')
        images = [selected]
        with st.container(horizontal=True):
            for suffix, mime in [('.png','image/png')]:
                export = selected.with_suffix(suffix)
                if export.is_file():
                    st.download_button('下载当前图 ' + suffix[1:].upper(), lambda path=export:path.read_bytes(), export.name, mime, key='current_figure_download_'+suffix, on_click='ignore')
        columns = 1
    else:
        if mode == '缩略图分页':
            count = (len(images) + 11) // 12
            page_key = 'figure_gallery_page'
            st.session_state[page_key] = min(max(1, int(st.session_state.get(page_key, 1))), count)
            page = st.number_input('缩略图页码', min_value=1, max_value=count, key=page_key)
            st.caption(f'第 {page}/{count} 页 · 每页最多 12 张')
            images = images[(page-1)*12:page*12]
        columns = st.number_input('每行图片数', min_value=1, max_value=3, value=3 if mode == '缩略图分页' else 1,
                                  key='figure_gallery_columns', persist_state='session')
    progress=st.progress(0.,text=f'正在载入图表预览：0/{len(images)} 张') if len(images)>1 else None
    panels = st.columns(columns)
    for index, path in enumerate(images):
        if progress is not None:
            progress.progress(index/len(images),text=f'正在载入预览 {index+1}/{len(images)} · {path.name}')
        with panels[index % columns]:
            try:
                # Only one source image is decoded at a time. Browser media is
                # bounded by preview resolution; no full-resolution image list.
                st.image(preview_image(path, max_side=600 if mode == '缩略图分页' else 1200 if mode == '全部图表' else 1400),
                         caption=title(path), alt=path.stem, width='stretch')
                coordinates = path.with_suffix('.csv')
                if coordinates.is_file():
                    st.download_button('下载此图 X、Y 数据', lambda p=coordinates: p.read_bytes(),
                                       coordinates.name, 'text/csv', key='figure_xy_'+path.stem,
                                       on_click='ignore')
                else:
                    st.caption('此图尚无坐标数据文件，请点击“更新图表”生成。')
            except (OSError, ValueError) as error:
                st.warning(f'{path.name}：无法生成预览：{error}；原导出文件保留。')
    if progress is not None:
        progress.progress(1.,text=f'图表预览处理完成：{len(images)}/{len(images)} 张')
