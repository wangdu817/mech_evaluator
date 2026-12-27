"""Searchable experiment inventory with a selection independent of its filter."""
from pathlib import Path
import hashlib
import streamlit as st

from .reader import load_experiment, is_generated_data_directory
from .selection_service import ExperimentSelection, normalized_paths
from .ui_state import invalidate_precheck


def merge_visible_selection(previous, visible, chosen):
    """A filter only edits its visible subset, never discards hidden selections."""
    visible = set(visible)
    return list(dict.fromkeys([p for p in previous if p not in visible] + list(chosen)))


def selection_from_editor_rows(previous, rows):
    """Apply the visible table by immutable absolute path, not current row order."""
    visible = [row['path'] for row in rows]
    chosen = [row['path'] for row in rows if row.get('已选') is True]
    return merge_visible_selection(previous, visible, chosen)


def editor_selection_from_changes(previous, original_rows, changes):
    # Streamlit sends original row offsets. Resolve against the rows captured
    # when this editor was rendered, never against a newly sorted/filtered list.
    rows = [dict(row) for row in original_rows]
    for index, cells in changes.get('edited_rows', {}).items():
        index = int(index)
        if 0 <= index < len(rows) and isinstance(cells.get('已选'), bool):
            rows[index]['已选'] = cells['已选']
    return selection_from_editor_rows(previous, rows)


def _selection_from_widgets(state, data_root):
    return ExperimentSelection.from_sources(
        state.get('input_datasets', []), state.get('input_extra', ''), data_root)


def _update_sources(state, previous, selection):
    state['input_datasets'] = list(selection.table)
    if selection.manual != previous.manual:
        state['input_extra'] = '\n'.join(selection.manual)
    if set(previous.table) != set(selection.table) or set(previous.manual) != set(selection.manual):
        invalidate_precheck(state)


def _commit_editor_selection(key, original_rows, data_root):
    state = st.session_state
    if state.get('dataset_editor_baseline_key') != key:
        return
    previous = _selection_from_widgets(state, data_root)
    chosen = editor_selection_from_changes(previous.paths, original_rows, state.get(key, {}))
    selection = previous.with_visible((row['path'] for row in original_rows), chosen)
    _update_sources(state, previous, selection)
    # Use the original editor rows for subsequent cumulative deltas.


@st.cache_data(max_entries=512, ttl=300, show_spinner=False)
def experiment_metadata(path, modified_ns, size):
    # stat identity invalidates the lightweight display cache. Numerical checks
    # still use the reader/runner's strict content identity before any run.
    try:
        experiment = load_experiment(path)
        issues = list(experiment.issues)
        return {'type': experiment.kind, 'groups': len(experiment.groups),
                'curves': len(experiment.observations),
                'status': '已解析，有待检查项' if issues else '已解析',
                'detail': '；'.join(issues)}
    except Exception as error:
        return {'type': '未确定', 'groups': None, 'curves': None,
                'status': '解析失败', 'detail': str(error)}


def experiment_selection_inventory(available, selected, data_root, project_view=None):
    selected = normalized_paths(selected, data_root)
    project_view = Path(project_view).resolve() if project_view else None
    frozen = [value for value in selected if is_generated_data_directory(Path(value).parent)]
    originals = [value for value in selected if value not in frozen]
    # Restore a project selection to a unique byte-identical library original.
    # Never leave an invisible dependency selected alongside checked rows.
    if frozen and project_view:
        from .models import file_hash
        by_hash = {}
        for value in normalized_paths(available, data_root):
            if is_generated_data_directory(Path(value).parent):
                continue
            try:
                by_hash.setdefault(file_hash(Path(value)), []).append(value)
            except OSError:
                continue
        for value in frozen:
            if not Path(value).is_relative_to(project_view):
                continue
            try:
                matches = by_hash.get(file_hash(Path(value)), [])
            except OSError:
                continue
            if len(matches) == 1:
                originals.append(matches[0])
    selected = list(dict.fromkeys(originals))
    paths = [value for value in normalized_paths(list(available) + selected, data_root)
             if not is_generated_data_directory(Path(value).parent)]
    return selected, paths, len(frozen)


def dataset_selection_matches_config(state, config, root):
    """Draft checkbox edits must be applied before checking or launching."""
    if 'input_datasets' not in state and 'input_extra' not in state:
        return True
    selection = _selection_from_widgets(state, state.get('data_root') or root)
    if any(is_generated_data_directory(Path(value).parent) for value in selection.table):
        return False
    return set(selection.paths) == set(normalized_paths(config.get('datasets', []), root))


def _source_label(item):
    return '、'.join('表格' if source == 'table' else '手动' for source in item.sources)


def render_experiment_selection(available, data_root):
    project_view = st.session_state.get('opened_project_directory')
    project_view = Path(project_view).resolve() if project_view else None
    state = st.session_state
    previous = _selection_from_widgets(state, data_root)
    if saved := state.get('selection_editing'):
        # Persisted selectors refer to the exact archived bytes. Include the
        # full library in the table without rebinding to a nearby original.
        selected = previous.table
        paths = normalized_paths([*available, *saved['config']['datasets'], *previous.table], data_root)
    elif state.get('selection_unknown'):
        selected = previous.table
        paths = normalized_paths([*available, *state.get('historical_datasets', [])], data_root)
    else:
        selected, paths, _ = experiment_selection_inventory(
            available, previous.table, data_root, project_view)
    selection = ExperimentSelection(tuple(selected), previous.manual)
    paths = list(dict.fromkeys([*paths, *selection.manual]))
    base = Path(data_root).expanduser().resolve()
    records = []
    for value in paths:
        path = Path(value)
        label = str(path.relative_to(base)) if path.is_relative_to(base) else str(path)
        if project_view and path.is_relative_to(project_view):
            label = '当前项目 / ' + str(path.relative_to(project_view))
        try:
            info = path.stat()
            metadata = experiment_metadata(value, info.st_mtime_ns, info.st_size)
        except OSError as error:
            metadata = {'type': '未确定', 'groups': None, 'curves': None,
                        'status': '无法读取', 'detail': str(error)}
        records.append({'path': value, 'label': label, **metadata})
    search = st.text_input('搜索实验文件或路径', key='dataset_search', persist_state='session').strip().casefold()
    kinds = ['全部'] + sorted({r['type'] for r in records})
    if st.session_state.get('dataset_type_filter', '全部') not in kinds:
        st.session_state['dataset_type_filter'] = '全部'
    kind = st.selectbox('实验类型', kinds, key='dataset_type_filter', persist_state='session',
                        help='此项只筛选表格显示，不会取消之前勾选的文件。')
    visible = [r for r in records if (kind == '全部' or r['type'] == kind)
               and (not search or search in r['label'].casefold())]
    options = [r['path'] for r in visible]
    visible_paths = set(options)
    hidden_paths = [path for path in selection.paths if path not in visible_paths]
    with st.container(horizontal=True):
        if st.button('全选当前筛选', disabled=not options):
            selection = selection.with_visible(options, options)
            state['dataset_editor_revision'] = state.get('dataset_editor_revision', 0) + 1
        if st.button('清空实验选择', disabled=not selection.paths):
            selection = ExperimentSelection()
            if 'input_extra' in state:
                state['input_extra'] = ''
            state['dataset_editor_revision'] = state.get('dataset_editor_revision', 0) + 1
        if hidden_paths and st.button(f'移除筛选外已选（{len(hidden_paths)} 份）'):
            selection = selection.without(hidden_paths)
            state['dataset_editor_revision'] = state.get('dataset_editor_revision', 0) + 1
    _update_sources(state, previous, selection)
    inventory = {item.path: item for item in selection.inventory(options)}
    hidden_items = [item for item in inventory.values() if item.hidden]
    if hidden_items:
        names = '、'.join(f"{item.path}（{_source_label(item)}）" for item in hidden_items)
        st.warning('以下筛选外 XML 仍已选中：' + names
                   + '。若本次只需要当前列表，请点击“移除筛选外已选”。')
    same_names = [item.path for item in inventory.values() if item.same_name]
    if same_names:
        st.caption('已选重名 XML：' + '、'.join(same_names))
    hidden = len(hidden_items)
    st.caption(f'已选择 {len(inventory)} 份 XML；当前筛选显示 {len(options)} 份'
               + (f'，另有 {hidden} 份已选文件在筛选外。' if hidden else '。'))
    if visible:
        rows = [{'path': r['path'], '已选': r['path'] in inventory,
                 '文件': r['label'],
                 '选择来源': _source_label(inventory[r['path']]) if r['path'] in inventory else '表格',
                 '类型': r['type'], '数据组数': r['groups'],
                 '曲线数': r['curves'], '解析状态': r['status'], '待检查事项': r['detail']}
                for r in visible]
        context = hashlib.sha256(repr((options, selection.manual)).encode()).hexdigest()[:16]
        key = f"dataset_editor_{context}_{st.session_state.get('dataset_editor_revision', 0)}"
        # Streamlit identifies the editor by its input data as well as its key.
        # Keep the original rows until a filter or bulk action replaces it;
        # checkbox changes are cumulative deltas against this stable baseline.
        if st.session_state.get('dataset_editor_baseline_key') != key:
            st.session_state['dataset_editor_baseline_key'] = key
            st.session_state['dataset_editor_baseline_rows'] = rows
        rows = st.session_state['dataset_editor_baseline_rows']
        st.data_editor(rows, key=key, hide_index=True, width='stretch', num_rows='fixed',
                       disabled=[name for name in rows[0] if name != '已选'],
                       column_config={'path': None,
                                      '已选': st.column_config.CheckboxColumn('已选', required=True)},
                       on_change=_commit_editor_selection, args=(key, rows, data_root))
    # The legacy app appends input_extra itself. T03 can consume the unified model.
    return list(selection.table)
