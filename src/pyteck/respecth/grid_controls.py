"""Explicit scan grids and their Streamlit configuration controls."""
import heapq
import math
import numpy as np


GROUP_MAX_POINTS = 10_000
COORD_REL_TOL = 1e-12
COORD_ABS_TOL = 1e-12
LOCAL_DEFAULT_EXTRA = 1
LOCAL_DEFAULT_RADIUS = 0.25
LOCAL_DEFAULT_MAX_EXTRA = 100


def _is_real_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _coords_close(a, b, rel_tol=COORD_REL_TOL, abs_tol=COORD_ABS_TOL):
    return math.isclose(float(a), float(b), rel_tol=rel_tol, abs_tol=abs_tol)


def dedupe_coordinates(values, *, rel_tol=COORD_REL_TOL, abs_tol=COORD_ABS_TOL):
    """Sort finite coordinates ascending and merge near-duplicates stably."""
    arr = np.asarray(list(values), dtype=float)
    if arr.size == 0:
        return []
    if not np.all(np.isfinite(arr)):
        raise ValueError('扫描坐标包含非有限值（NaN/Inf）')
    ordered = np.sort(arr)
    unique = [float(ordered[0])]
    for val in ordered[1:]:
        fval = float(val)
        if not _coords_close(fval, unique[-1], rel_tol=rel_tol, abs_tol=abs_tol):
            unique.append(fval)
    return unique


def validate_local_options(options, scan_name):
    """Validate and normalize grid.mode='local' parameters (SPEC §4)."""
    k = options.get('extra_per_point', LOCAL_DEFAULT_EXTRA)
    if type(k) is not int or not 0 <= k <= 8:
        raise ValueError('grid.extra_per_point 必须为 0 到 8 的整数')
    f = options.get('radius_fraction', LOCAL_DEFAULT_RADIUS)
    if not _is_real_number(f) or not 0 < f <= 0.5:
        raise ValueError('grid.radius_fraction 必须满足 0 < f <= 0.5')
    cap = options.get('max_extra_per_group', LOCAL_DEFAULT_MAX_EXTRA)
    if type(cap) is not int or cap < 0:
        raise ValueError('grid.max_extra_per_group 必须为非负整数')
    raw_gap = options.get('max_gap')
    max_gap = None
    if raw_gap is not None:
        if isinstance(raw_gap, dict):
            for key, val in raw_gap.items():
                if val is None:
                    continue
                if not _is_real_number(val) or val <= 0:
                    raise ValueError(f'{key}: grid.max_gap 必须为大于零的有限 SI 间距')
            chosen = raw_gap.get(scan_name)
            max_gap = float(chosen) if chosen is not None else None
        elif _is_real_number(raw_gap) and raw_gap > 0:
            max_gap = float(raw_gap)
        else:
            raise ValueError(f'{scan_name}: grid.max_gap 必须为大于零的有限 SI 间距')
    return {
        'extra_per_point': k,
        'radius_fraction': float(f),
        'max_extra_per_group': cap,
        'max_gap': max_gap,
    }


def _bump(reasons, key, amount=1):
    if amount > 0:
        reasons[key] = reasons.get(key, 0) + amount


def _contains_coord(sorted_coords, value, rel_tol=COORD_REL_TOL, abs_tol=COORD_ABS_TOL):
    return any(_coords_close(value, existing, rel_tol=rel_tol, abs_tol=abs_tol) for existing in sorted_coords)


def plan_local_grid(xs, options, scan_name, *, spans=None):
    """Deterministic local neighborhood densification with full provenance (SPEC §4).

    `spans` optionally supplies contiguous lists of valid SI coordinates within
    ONE physical group separated by cancelled/invalid raw rows so spans never
    bridge across gaps while sharing the single physical-group budget.
    """
    params = validate_local_options(options, scan_name)
    k = params['extra_per_point']
    f = params['radius_fraction']
    max_extra = params['max_extra_per_group']
    max_gap = params['max_gap']

    raw_spans = [xs] if spans is None else list(spans)
    span_anchors = [dedupe_coordinates(span) for span in raw_spans]
    span_anchors = [span for span in span_anchors if span]
    all_anchors = dedupe_coordinates(val for span in span_anchors for val in span)
    n_total = len(all_anchors)
    if n_total > GROUP_MAX_POINTS:
        raise ValueError(
            f'{scan_name}: 原始唯一坐标数 {n_total} 超过每组上限 {GROUP_MAX_POINTS}，需拆组处理（严禁截断实验点）'
        )

    loss_reasons = {}
    round_logs = []
    group_room = max(0, GROUP_MAX_POINTS - n_total)
    raw_budget = k * n_total
    budget = min(raw_budget, max_extra, group_room)
    if n_total < 2:
        _bump(loss_reasons, 'insufficient_points', n_total)
        budget = 0
    elif k == 0:
        _bump(loss_reasons, 'extra_per_point_zero', n_total)
    elif max_extra == 0:
        _bump(loss_reasons, 'max_extra_per_group', raw_budget)
    elif group_room == 0:
        _bump(loss_reasons, 'group_limit', raw_budget)
    else:
        if max_extra < raw_budget and max_extra <= group_room:
            _bump(loss_reasons, 'max_extra_per_group_cap', raw_budget - max_extra)
        elif group_room < raw_budget:
            _bump(loss_reasons, 'group_limit_cap', raw_budget - group_room)

    if budget == 0 or not any(len(span) >= 2 for span in span_anchors):
        if n_total >= 2 and not any(len(span) >= 2 for span in span_anchors):
            _bump(loss_reasons, 'isolated_endpoint', n_total)
        return {
            'mode': 'local',
            'scan_name': scan_name,
            'parameters': params,
            'anchors': all_anchors,
            'unique_count': n_total,
            'budget': budget,
            'added_count': 0,
            'candidates': [],
            'rounds': round_logs,
            'loss_reasons': loss_reasons,
            'grid': list(all_anchors),
        }

    # Build per-span anchor state so spans never bridge across breaks.
    span_states = []
    for span in span_anchors:
        if len(span) < 2:
            _bump(loss_reasons, 'isolated_endpoint', len(span))
            continue
        state = []
        for idx, x in enumerate(span):
            left = span[idx - 1] if idx > 0 else None
            right = span[idx + 1] if idx < len(span) - 1 else None
            if left is not None and max_gap is not None and (x - left) > max_gap:
                left = None
            if right is not None and max_gap is not None and (right - x) > max_gap:
                right = None
            state.append({
                'x': x,
                'left': left,
                'right': right,
                'last_side': None,
                'used_left': 0,
                'used_right': 0,
            })
        span_states.append(state)

    accepted = []
    accepted_coords = list(all_anchors)
    remaining = budget
    for round_idx in range(1, k + 1):
        if remaining <= 0:
            round_logs.append({'round': round_idx, 'generated': 0, 'deduped': 0, 'kept': 0, 'remaining_before': 0})
            break
        raw_candidates = []
        for state in span_states:
            for item in state:
                x = item['x']
                left = item['left']
                right = item['right']
                if left is None and right is None:
                    _bump(loss_reasons, 'max_gap', 1)
                    continue
                if left is None:
                    side = 'right'
                elif right is None:
                    side = 'left'
                elif item['last_side'] is None:
                    d_left = x - left
                    d_right = right - x
                    # Closer legal adjacent endpoint; equidistant ties prefer right.
                    if d_right < d_left or math.isclose(d_left, d_right, rel_tol=COORD_REL_TOL, abs_tol=COORD_ABS_TOL):
                        side = 'right'
                    else:
                        side = 'left'
                else:
                    side = 'left' if item['last_side'] == 'right' else 'right'
                item['last_side'] = side
                if side == 'right':
                    item['used_right'] += 1
                    m = item['used_right']
                    y = right
                else:
                    item['used_left'] += 1
                    m = item['used_left']
                    y = left
                coord = x + (y - x) * f / m
                lo, hi = (x, y) if x < y else (y, x)
                if not math.isfinite(coord) or not (lo < coord < hi):
                    _bump(loss_reasons, 'numerical_collision', 1)
                    continue
                raw_candidates.append({
                    'coordinate': float(coord),
                    'anchor': float(x),
                    'other_endpoint': float(y),
                    'side': side,
                    'round': round_idx,
                    'side_step': m,
                    'radius_fraction': float(f),
                    'fraction': float(f / m),
                    'rule': 'local',
                })

        # Sort stably by coordinate then provenance fields.
        raw_candidates.sort(key=lambda c: (c['coordinate'], c['anchor'], c['other_endpoint'], c['side']))

        # Deduplicate against anchors, previously accepted rounds, and earlier candidates in this round.
        unique_round = []
        round_seen = list(accepted_coords)
        deduped = 0
        for cand in raw_candidates:
            if _contains_coord(round_seen, cand['coordinate']):
                deduped += 1
                _bump(loss_reasons, 'duplicate_coordinate', 1)
                continue
            round_seen.append(cand['coordinate'])
            unique_round.append(cand)

        c_count = len(unique_round)
        if c_count > remaining:
            b = remaining
            chosen = [unique_round[math.floor((j + 0.5) * c_count / b)] for j in range(b)]
            _bump(loss_reasons, 'budget_cap', c_count - b)
        else:
            chosen = unique_round

        for cand in chosen:
            accepted.append(cand)
            accepted_coords.append(cand['coordinate'])
        remaining -= len(chosen)
        round_logs.append({
            'round': round_idx,
            'generated': len(raw_candidates),
            'deduped': deduped,
            'kept': len(chosen),
            'remaining_after': remaining,
        })

    accepted.sort(key=lambda c: (c['coordinate'], c['round'], c['anchor'], c['other_endpoint'], c['side']))
    return {
        'mode': 'local',
        'scan_name': scan_name,
        'parameters': params,
        'anchors': all_anchors,
        'unique_count': n_total,
        'budget': budget,
        'added_count': len(accepted),
        'candidates': accepted,
        'rounds': round_logs,
        'loss_reasons': loss_reasons,
        'grid': sorted(all_anchors + [c['coordinate'] for c in accepted]),
    }


def scan_grid(xs, options, kind, scan_name):
    mode = options.get('mode', 'legacy')
    if mode == 'local':
        return np.asarray(plan_local_grid(xs, options, scan_name)['grid'], dtype=float)
    xs = np.unique(xs)
    if mode == 'none':
        return xs
    if mode == 'step':
        step = options.get('steps', {}).get(scan_name, options.get('step'))
        if not isinstance(step, (int, float)) or isinstance(step, bool) or not math.isfinite(step) or step <= 0:
            raise ValueError(f'{scan_name}: 请设置大于零的有限变量间隔（内部单位）')
        ratio = (xs[-1] - xs[0]) / step
        if not math.isfinite(ratio) or ratio > 10000:
            raise ValueError('变量间隔过小：每组最多 10000 个工况')
        count = int(math.floor(ratio)) + 1
        if count + len(xs) > 10000:
            raise ValueError('变量间隔过小：每组最多 10000 个工况')
        return np.unique(np.r_[xs, xs[0] + np.arange(count) * step])
    count = options.get('points', 25 if kind == 'flame' else 100)
    if not isinstance(count, int) or isinstance(count, bool) or not 2 <= count <= 10000:
        raise ValueError('grid.points must be an integer from 2 to 10000')
    if mode == 'legacy':
        return np.unique(np.r_[xs, np.linspace(xs[0], xs[-1], count)])
    if mode != 'count':
        raise ValueError(f'Unknown grid.mode: {mode}')
    # Preserve every original coordinate; repeatedly divide the largest gap.
    points = list(xs)
    gaps = [(-(b-a), a, b) for a, b in zip(xs[:-1], xs[1:])]
    heapq.heapify(gaps)
    while len(points) < count and gaps:
        _, a, b = heapq.heappop(gaps)
        mid = (a+b)/2
        if not a < mid < b:
            continue
        points.append(mid)
        heapq.heappush(gaps, (-(mid-a), a, mid))
        heapq.heappush(gaps, (-(b-mid), mid, b))
    return np.sort(points)


def render_grid_controls(data, root, disabled=False):
    import streamlit as st
    import yaml
    from .reader import load_experiment
    if disabled:
        st.caption('任务运行中，加密设置只读。')
        return
    options = data.get('grid', {})
    entries = data.get('mechanisms', [])
    choices = ['全部机理（统一设置）'] + [entry['id'] for entry in entries]
    target = st.selectbox('加密设置应用范围', choices, key='grid_mechanism_target', persist_state='session')
    if target != choices[0]:
        selected_entry = next(entry for entry in entries if entry['id'] == target)
        options = selected_entry.get('grid', options)
    signature = target + yaml.safe_dump(options, sort_keys=True)
    if st.session_state.get('grid_controls_source') != signature:
        st.session_state['grid_controls_source'] = signature
        st.session_state['grid_enabled_input'] = options.get('enabled', False)
        st.session_state['grid_mode_input'] = '变量间隔' if options.get('mode') == 'step' else '总点数'
        st.session_state['grid_count_input'] = int(options.get('points', 100))
        for name, _, factor, default in SCANS:
            st.session_state['grid_step_' + name] = float(options.get('steps', {}).get(name, options.get('step', default * factor))) / factor
    st.subheader('绘图加密工况')
    enabled = st.checkbox('增加绘图模拟点', key='grid_enabled_input', persist_state="session")
    mode = st.session_state['grid_mode_input']
    if enabled:
        mode = st.radio('加密方式', ['总点数', '变量间隔'], horizontal=True, key='grid_mode_input', persist_state="session")
        if mode == '总点数':
            st.number_input('每组总点数（包含原始实验坐标）', min_value=2, max_value=10000, step=1, key='grid_count_input', persist_state="session")
        else:
            names = set()
            for path in data.get('datasets', []):
                try:
                    names.update(g.scan_name for g in load_experiment(root / path).groups)
                except (OSError, ValueError):
                    pass
            for name, label, factor, default in SCANS:
                if name in names or not names:
                    st.number_input(label, min_value=0.000001, format='%g', key='grid_step_' + name, persist_state="session")
    if st.button('应用加密设置'):
        grid = {**options, 'enabled': enabled, 'mode': 'count' if mode == '总点数' else 'step'}
        if mode == '总点数':
            grid['points'] = st.session_state['grid_count_input']
        else:
            grid['steps'] = {name: st.session_state.get('grid_step_' + name, options.get('steps', {}).get(name, default * factor) / factor) * factor for name, _, factor, default in SCANS}
        if target == choices[0]:
            data['grid'] = grid
            for entry in entries:
                entry.pop('grid', None)
        else:
            selected_entry['grid'] = grid
        from .ui_state import apply_config
        apply_config(st.session_state, data)
        from .ui_feedback import action_success
        detail = ('每组总点数 ' + str(grid['points'])) if mode == '总点数' else '按变量间隔生成'
        if not enabled:
            detail = '已关闭绘图加密，仅使用原始实验工况'
        action_success(f'加密设置已应用到 {target}：{detail}。已更新当前运行配置；请重新检查任务。')
        st.rerun()


SCANS = [('temperature', '温度间隔（K）', 1., 20.),
         ('time', '时间间隔（s）', 1., 1e-5),
         ('distance', '轴向距离间隔（mm）', .001, .1),
         ('equivalence ratio', '当量比间隔', 1., .1),
         ('pressure', '压力间隔（atm）', 101325., .1),
         ('residence time', '停留时间间隔（s）', 1., .01)]
