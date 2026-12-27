import csv
from pathlib import Path

import numpy as np
import pytest

from pyteck.respecth import reporting
from pyteck.respecth.reader import load_experiment


def test_csv_uses_displayed_units_and_only_selected_curves(tmp_path):
    experiment = load_experiment(Path(__file__).resolve().parents[1] /
                                 'examples/respecth/synthetic-ignition.xml')
    series = experiment.observations[0]
    records = [dict(series_id=series.id, role='scoring', point_index=point,
                    scan_value=x, mechanism='test-model', status='success' if i != 1 else 'failed',
                    predicted=2 * y)
               for i, (point, x, y) in enumerate(zip(series.point_indices, series.x, series.y))]
    fig, ax = reporting.plt.subplots()
    try:
        reporting._plot_series(ax, experiment, series, records, {'test-model': 'blue'}, {})
        assert set(ax.get_legend_handles_labels()[1]) == {'Exp.', 'Predicted (test-model)'}
        # Error-bar cap and interval artists must never become exported curves.
        reporting._save_plot_points(fig, tmp_path/'points.csv')
        with (tmp_path/'points.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        observed = [r for r in rows if r['曲线'] == 'Experiment']
        predicted = [r for r in rows if r['曲线'] == 'test-model']
        assert len(observed) == len(series.x)
        assert len(predicted) == len(series.x) - 1
        assert float(observed[0]['X']) == pytest.approx(1000 / series.x[0])
        assert float(observed[0]['Y']) == pytest.approx(series.y[0] * 1e6)
        assert float(predicted[0]['Y']) == pytest.approx(series.y[-1] * 2e6)
        assert {r['X轴（含单位）'] for r in rows} == {'1000/T (K⁻¹)'}
        assert all('µs' in r['Y轴（含单位）'] for r in rows)
        assert all(r['set'] == series.group_id and r['曲线ID'] == series.id for r in rows)
        assert not any('predicted' in key or 'status' in key for key in rows[0])
    finally:
        reporting.plt.close(fig)


def test_saved_figure_has_coordinate_sidecar_and_ignores_hidden_panels(tmp_path):
    fig, axes = reporting.plt.subplots(1, 2)
    try:
        experiment = type('Experiment', (), {'path': 'sample.xml'})()
        series = type('Series', (), {'group_id': 'dg1', 'id': 'curve1'})()
        for ax in axes:
            ax.set_xlabel('Temperature (K)')
            ax.set_ylabel('OH (ppm)')
            reporting._record_plot_points(ax, experiment, series, 'model',
                                          [900, 1000, 1100], [1, np.nan, 3])
        axes[1].set_visible(False)
        files = reporting._save_figure(fig, tmp_path, 'figure', {})
        assert len(files) == 1 and Path(files[0]).is_file()
        with (tmp_path/'figure.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        assert [(r['子图'], float(r['X']), float(r['Y'])) for r in rows] == [
            ('1', 900, 1), ('1', 1100, 3)]
    finally:
        reporting.plt.close(fig)
