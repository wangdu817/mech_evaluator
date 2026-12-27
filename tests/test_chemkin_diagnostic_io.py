"""Documented GetSolution 1-D structure and explicit SEN label contracts."""
import h5py
import pytest

from pyteck.respecth.backends.diagnostic_io import (
    DiagnosticFormatError, read_ckcsv, sensitivity_at_coordinate, save_sensitivity,
)


def fixture(tmp_path):
    path = tmp_path/'solution.ckcsv'
    # Row labels intentionally arbitrary: the exporter must supply their mapping.
    path.write_text('label, solution_no_1, 2\ntime,(sec),0,0.001,\n'
                    'temperature,(K),300,1200\n'
                    'coefficient-r2,(),0,-2D-3\ncoefficient-r1,(),0,1e-2\n', encoding='utf-8')
    return read_ckcsv(path)[0]


def extract(block, **updates):
    settings = dict(coordinate_name='time', coordinate=.001, baseline_name='temperature',
                    coefficient_rows={0:'coefficient-r1', 1:'coefficient-r2'},
                    requested_indices=[1, 0], basis='temperature', complete=True,
                    parameter_definition='native A-factor')
    return sensitivity_at_coordinate(block, **{**settings, **updates})


def test_explicit_reaction_mapping_and_temperature_only_hdf5(tmp_path):
    data = extract(fixture(tmp_path))
    assert data['reaction_indices'] == [1, 0]
    assert data['coefficient'] == pytest.approx([-.002, .01])
    assert data['derivative'] == pytest.approx([-2.4, 12.])
    assert data['baseline_unit'] == '(K)'
    path = save_sensitivity(tmp_path/'native.h5', data, case_id='case', mechanism_sha256='hash')
    with h5py.File(path) as stream:
        assert stream.attrs['backend'] == 'chemkin'
        assert 'temperature/coefficient' in stream
        assert 'X' not in stream and 'Y' not in stream and 'C' not in stream


@pytest.mark.parametrize('updates', [
    {'complete':False}, {'normalization':'maximum'}, {'coordinate':.0005},
    {'requested_indices':[0, 2]}, {'requested_indices':[True]},
    {'coefficient_rows':{0:'coefficient-r1',1:'coefficient-r1'}},
])
def test_incomplete_or_ambiguous_sen_is_not_silently_used(tmp_path, updates):
    with pytest.raises(DiagnosticFormatError):
        extract(fixture(tmp_path), **updates)


def test_zero_baseline_cannot_recover_derivative_from_normalized_data(tmp_path):
    block = fixture(tmp_path)
    block.row('temperature').values[1] = 0.
    data = extract(block)
    assert data['coefficient'] == [None, None]
    assert data['derivative'] == [None, None]
    assert not data['derivative_available']


@pytest.mark.parametrize('text', [
    'time,(sec),0,1',
    'label, x, 2\ntime,(sec),0',
    'label, x, 2\ntime,(sec),0,nan',
    'label, x, 2\ntime,(sec),0,bad',
    'label_2D,temperature,(K),2,2',
    'label,x,2',
])
def test_unknown_truncated_nonfinite_and_contour_rejected(tmp_path, text):
    path = tmp_path/'bad.ckcsv'
    path.write_text(text, encoding='utf-8')
    with pytest.raises(DiagnosticFormatError):
        read_ckcsv(path)


def test_duplicate_row_names_rejected_at_selection_not_overwritten(tmp_path):
    block = fixture(tmp_path)
    block.rows.append(block.rows[-1])
    with pytest.raises(DiagnosticFormatError, match='Expected one native row'):
        extract(block)
