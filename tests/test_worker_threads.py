import pytest
import numpy as np
from threadpoolctl import threadpool_info, threadpool_limits

from pyteck.respecth import process_entry, solvers, compact_storage


@pytest.mark.parametrize('fails', [False, True])
def test_case_worker_limits_nested_blas_and_restores_after_exit(monkeypatch, fails):
    result = object()
    monkeypatch.setattr(compact_storage, 'retain_plot_result', lambda value: value)

    def solve(*args):
        np.dot(np.ones((4, 4)), np.ones((4, 4)))
        assert all(pool['num_threads'] == 1 for pool in threadpool_info()
                   if pool['user_api'] == 'blas')
        if fails:
            raise RuntimeError('solver failure')
        return result

    monkeypatch.setattr(solvers, 'simulate_case', solve)
    with threadpool_limits(limits=2, user_api='blas'):
        before = threadpool_info()
        if fails:
            with pytest.raises(RuntimeError, match='solver failure'):
                process_entry.execute_case({}, '.', None)
        else:
            assert process_entry.execute_case({}, '.', None) is result
        assert threadpool_info() == before
