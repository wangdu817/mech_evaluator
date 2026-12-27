"""Small importable worker entry point, independent of UI hot reloads."""


def execute_case(case, output, cancel_file):
    from pathlib import Path
    if cancel_file and Path(cancel_file).resolve().parent != Path(output).resolve():
        raise ValueError('Calculation cancellation marker must be inside its private staging directory')
    from pyteck.respecth.solvers import simulate_case
    from threadpoolctl import threadpool_limits
    import gc
    try:
        from pyteck.respecth.compact_storage import retain_plot_result
        # Parallelism is provided by the controlled calculation slots. Nested BLAS pools
        # otherwise multiply dozens of threads per worker on large machines.
        with threadpool_limits(limits=1, user_api='blas'):
            return retain_plot_result(simulate_case(case, output, cancel_file))
    finally:
        gc.collect()
