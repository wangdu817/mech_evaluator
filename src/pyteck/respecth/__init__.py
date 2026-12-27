"""ReSpecTh extension public API; legacy PyTeCK remains available."""
from .models import (RunConfig, Experiment, Condition, ObservationSeries,
                     SimulationCase, CaseResult)
from .reader import load_experiment, validate_experiment, discover_experiments
from .cases import prepare_mechanism, build_cases
from .solvers import simulate_case
from .evaluation import evaluate_results
from .reporting import render_figures, export_results
from .runner import load_config, load_run


def run_project(config, progress=None, cancel_event=None, *, force_rerun=False, discard_previous=False):
    """Submit through the controlled workspace. Cancellation uses attempt RPCs."""
    from .models import digest
    from .runner import project_root
    from .workspace_entry import check_config, connect, submit, wait_attempt

    if cancel_event is not None or discard_previous:
        raise ValueError("Use attempt.cancel for cancellation. In-place discard is disabled.")
    config = config if isinstance(config, RunConfig) else RunConfig.from_dict(config)
    if config.retry_failed:
        raise ValueError("Retry requires an explicit source and the run.retry_failed RPC.")
    client = connect(project_root(), start=True)
    plan = check_config(client, config, simulation_id=digest(["api", config.output]),
                        operation="recompute" if force_rerun else "start")
    receipt = submit(client, plan)
    latest = wait_attempt(client, receipt)
    if latest["phase"] not in {"completed", "cancelled"}:
        raise RuntimeError(latest.get("reason") or latest["phase"])
    manifest, _, _, _ = load_run(client.identity.path / latest["output_ref"])
    if progress:
        progress(len(manifest["results"]), len(manifest["cases"]), "", latest["phase"])
    return manifest

__all__ = ["RunConfig", "Experiment", "Condition", "ObservationSeries", "SimulationCase",
           "CaseResult", "load_experiment", "validate_experiment", "discover_experiments",
           "prepare_mechanism", "build_cases", "simulate_case", "evaluate_results",
           "render_figures", "export_results", "run_project", "load_config", "load_run"]
