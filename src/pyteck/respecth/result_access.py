"""Read-only access to frozen numerical results and L2-owned derivations."""
from dataclasses import asdict, replace
import json
from pathlib import Path
import shutil

from .models import (Condition, DataGroup, Experiment, ObservationSeries, Property,
                     CaseResult, case_from_dict, file_hash, result_from_dict)
from .runner import load_run, project_root


def portable_view(directory, *, workspace=None):
    directory = Path(directory).resolve()
    for parent in (directory, *directory.parents):
        if (parent / "revision.json").is_file() and parent.parent.name == "revisions":
            from .project_repository import materialize_revision
            from .workspace_access import require_writer
            view_root = workspace or project_root() / ".pyteck/tmp/portable-views"
            require_writer(view_root)
            return materialize_revision(parent, view_root) / directory.relative_to(parent)
    return directory


def parse_frozen_models(plan, outcomes):
    from .project_archive import _safe_name

    experiments = []
    series_ids = set()
    for entry in plan["experiments"]:
        exp = dict(entry)
        ref = exp["id"]
        if not isinstance(ref, str) or "/" in ref or not ref or not _safe_name(ref):
            raise ValueError("Invalid frozen experiment identity")
        exp["common_properties"] = [Property(**item) for item in exp["common_properties"]]
        exp["groups"] = [DataGroup(**{**group, "properties": [Property(**a) for a in group["properties"]],
                                       "conditions": [Condition(**a) for a in group["conditions"]]})
                         for group in exp["groups"]]
        exp["observations"] = [ObservationSeries(**item) for item in exp["observations"]]
        for series in exp["observations"]:
            if series.id in series_ids or not len(series.x) == len(series.y) == len(series.point_indices) == len(series.raw_values):
                raise ValueError("Invalid or repeated frozen observation series")
            series_ids.add(series.id)
            if len(series.uncertainty) < len(series.x):
                series.uncertainty += [None] * (len(series.x) - len(series.uncertainty))
        experiments.append(Experiment(**exp))
    experiment_ids = {exp.id for exp in experiments}
    if len(experiment_ids) != len(experiments):
        raise ValueError("Repeated frozen experiment")
    cases = []
    catalog = plan.get("snapshot_mechanisms", {})
    for item in plan["cases"]:
        case = dict(item)
        if "_snapshot_mechanism" in case:
            case["mechanism"] = catalog[case.pop("_snapshot_mechanism")]
        cases.append(case_from_dict(case))
    case_ids = {case.id for case in cases}
    if len(case_ids) != len(cases):
        raise ValueError("Repeated frozen case")
    for case in cases:
        if case.experiment_id not in experiment_ids:
            raise ValueError("Case refers to an unknown experiment")
        if any(target.get("series_id", target["key"]) not in series_ids or
               not isinstance(target.get("point_indices"), list) or not isinstance(target.get("group_id"), str)
               for target in case.targets):
            raise ValueError("Case refers to an unknown observation target")
    results = [result_from_dict(item) for item in outcomes["results"]]
    result_ids = {result.case_id for result in results}
    if len(result_ids) != len(results) or not result_ids <= case_ids:
        raise ValueError("Result refers to an unknown or repeated case")
    return cases, experiments, results


def load_frozen_run(directory, *, verify_xml=True):
    """Read a native manifest without runtime discovery, solver work or recovery writes."""
    from .recovery import reconcile_results
    from .reader import load_experiment

    directory = Path(directory)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") == "running" or (manifest.get("execution", {}).get("dispatch_protocol") == 1
            and not manifest.get("execution", {}).get("dispatch_projection") and manifest.get("status") != "snapshot"):
        indexed = reconcile_results(directory, manifest)
        manifest["results"] = [indexed[case["id"]] for case in manifest["cases"] if case["id"] in indexed]
    if any("groups" not in exp for exp in manifest["experiments"]):
        records = []
        for record in manifest["experiments"]:
            exp = load_experiment(directory / "inputs" / f'{record["id"]}.xml')
            exp.id, exp.path = record["id"], record["path"]
            for series, original in zip(exp.observations, record["observations"]):
                series.id = original["id"]
            records.append(asdict(exp))
        manifest["experiments"] = records
    cases, experiments, results = parse_frozen_models(manifest, manifest)
    if verify_xml:
        for exp in experiments:
            if file_hash(directory / "inputs" / f"{exp.id}.xml") != exp.sha256:
                raise ValueError("Frozen XML does not match the saved input hash")
    for result in results:
        if result.history_path and not Path(result.history_path).is_absolute():
            result.history_path = str(directory / result.history_path)
    return manifest, experiments, cases, results


def load_package_run(directory, head):
    """Project healthy numerical objects. References stay relative to their verified generation."""
    from .result_package import package_json
    from .project_archive import _regular
    from .project_repository import _extended

    directory = Path(directory)
    def healthy(ref):
        return head["files"].get(ref, {}).get("status") == "verified"
    if not all(healthy(ref) for ref in ("run/plan.json", "run/outcomes.json")):
        return {"status": "snapshot", "config": {}, "cases": [], "results": [], "experiments": [],
                "result_head": head}, [], [], []
    documents = []
    for name in ("run/plan.json", "run/outcomes.json"):
        path = _extended(directory / name)
        if _regular(path).st_size != head["files"][name]["size"] or file_hash(path) != head["files"][name]["sha256"]:
            raise ValueError("Pinned result generation changed")
        documents.append(package_json(path))
    plan, outcomes = documents
    cases, experiments, results = parse_frozen_models(plan, outcomes)
    experiments = [exp for exp in experiments if healthy(f"inputs/{exp.id}.xml")]
    ids = {exp.id for exp in experiments}
    cases = [case for case in cases if case.experiment_id in ids]
    case_ids = {case.id for case in cases}
    results = [result for result in results if result.case_id in case_ids]
    histories = head["histories"]
    committed_count = len(results)
    if head["completeness"] == "partial":
        indexed = {result.case_id for result in results}
        results.extend(CaseResult(case.id, "pending_at_snapshot", reason="Not committed")
                       for case in cases if case.id not in indexed)
    for result in results:
        history = histories.get(result.case_id, {})
        result.history_path = str(directory / history["file"]) if history.get("status") == "verified" else ""
    config = {**plan["config"], "output": str(directory)}
    manifest = {"status": "snapshot", "config": config, "result_quality_at_export": outcomes.get("source_quality", {}), "experiments": [asdict(e) for e in experiments],
                "cases": [asdict(c) for c in cases], "results": [asdict(r) for r in results],
                "run_id": head["run_id"], "plan_id": head["plan_id"], "result_head": head,
                "snapshot": {"generation": head["generation"], "completeness": head["completeness"],
                             "committed_cases": committed_count, "pending_cases": head["pending_cases"],
                             "source_status": plan["source_status"]}}
    return manifest, experiments, cases, results


def require_capability(head, capability):
    from .result_package import ResultPackageError
    if not head["capabilities"].get(capability):
        raise ResultPackageError(head, capability)


def load_result_view(output, *, completed_snapshot=False):
    from .result_package import import_result, is_package, ResultPackageError

    source = Path(output).absolute()
    if is_package(source):
        parent = project_root() / ".pyteck/tmp/result-library"
        head = import_result(source, parent)
        if head["status"] == "quarantined":
            raise ResultPackageError(head)
        directory = Path(head.pop("directory"))
        return directory, load_package_run(directory, head)
    directory = source.resolve()
    if not directory.is_relative_to(project_root()):
        raise ValueError("Saved result directory must be inside the project")
    directory = portable_view(directory)
    progress = directory / "progress.json"
    if progress.is_file():
        status = json.loads(progress.read_text(encoding="utf-8")).get("status")
        completed_snapshot = completed_snapshot or status == "running"
    marker = directory / "manifest.json"
    if marker.is_file():
        completed_snapshot |= json.loads(marker.read_text(encoding="utf-8")).get("status") == "running"
    if not completed_snapshot:
        if marker.is_file() and json.loads(marker.read_text(encoding="utf-8")).get("result_head"):
            return directory, load_frozen_run(directory)
        try:
            return directory, load_run(directory)
        except ValueError as error:
            if str(error) != "Run is still active; wait for completion or cancel before post-processing":
                raise
    from .live_snapshot import create_completed_snapshot
    snapshot = create_completed_snapshot(directory)
    return snapshot, load_run(snapshot)


def write_run_projection(source, destination, head, *, copy_figures=False):
    """Copy only verified inputs and numeric records for legacy offline consumers."""
    from .atomic_io import atomic_json
    from .project_repository import _extended

    manifest, experiments, cases, results = load_package_run(source, head)
    destination.mkdir(parents=True, exist_ok=False)
    if experiments:
        shutil.copytree(_extended(source / "inputs"), _extended(destination / "inputs"))
    for case in cases:
        ref = case.mechanism.path
        candidate = source / ref
        case.mechanism.path = str(candidate) if head["files"].get(ref, {}).get("status") == "verified" else ""
    manifest["cases"] = [asdict(case) for case in cases]
    if (source / "histories").is_dir():
        shutil.copytree(_extended(source / "histories"), _extended(destination / "histories"))
    for result in results:
        if result.history_path:
            result.history_path = str(destination / Path(result.history_path).relative_to(source))
    if copy_figures and (source / "derived/figures").is_dir():
        shutil.copytree(source / "derived/figures", destination / "figures")
    manifest["config"]["output"] = str(destination)
    manifest["results"] = [asdict(result) for result in results]
    atomic_json(destination / "manifest.json", manifest)
    return manifest, experiments, cases, results


def offline_evaluation(manifest, experiments, cases, results, scoring):
    """Recalculate with T06 scoring using verified prediction-only projections."""
    from .evaluation import evaluate_results
    from .recovery import _prediction_digest

    head = manifest.get("result_head") or {}
    provenance = manifest.get("result_quality_at_export", {})
    histories = head.get("histories", {})
    cases_by_id = {case.id: case for case in cases}
    evaluated, retained = [], {}
    for result in results:
        quality = provenance.get(result.case_id) if isinstance(provenance, dict) else None
        history = histories.get(result.case_id, {})
        if (not isinstance(quality, dict) or head.get("completeness") != "lightweight"
                or history.get("status") != "absent" or result.history_path):
            evaluated.append(result)
            continue
        validation = result.validation
        if quality.get("numerical_verification") == "failed":
            validation = {"requested": True, "passed": False}
        elif quality.get("numerical_verification") == "unknown":
            validation = {"requested": True}
        view = replace(result, validation=validation)
        if (quality.get("history_integrity") in {"complete", "legacy_complete"}
                and result.case_id in cases_by_id and result.status == "success"):
            targets = sorted(result.predictions)
            receipt = {"schema": 1, "sha256": None, "level": "absent", "axes": {}, "targets": targets,
                       "prediction_digest": _prediction_digest(asdict(view), targets)}
            view = replace(view, metadata={**view.metadata, "storage_mode": "absent", "history_receipt": receipt})
        retained[result.case_id] = {key: quality[key] for key in
            ("solve_completed", "history_level", "history_integrity", "numerical_verification", "history_reason")
            if key in quality}
        evaluated.append(view)
    evaluation = evaluate_results(experiments, evaluated, scoring, cases)
    for row in evaluation["rows"]:
        row.update(retained.get(row["case_id"], {}))
    return evaluation


def derive_result(source, destination, operation, *, options=None, head=None):
    """Write a derivative from a pinned view to an independent directory."""
    from .atomic_io import atomic_json
    from .reporting import export_results, render_figures
    from .workspace_access import require_writer

    source, destination = Path(source).resolve(), Path(destination).resolve()
    require_writer(destination)
    if destination.exists() or destination.is_relative_to(source):
        raise ValueError("Postprocessing requires an unused independent directory")
    if options is not None and not isinstance(options, dict):
        raise ValueError("Postprocessing options must be an object")
    if operation not in {"score", "redraw"}:
        raise ValueError("Unknown postprocessing operation")
    if head is not None:
        require_capability(head, "can_score" if operation == "score" else "can_plot")
    try:
        if head is not None:
            manifest, experiments, cases, results = write_run_projection(source, destination, head)
        else:
            manifest, experiments, cases, results = load_run(source)
            shutil.copytree(source, destination)
            for item in manifest["results"]:
                if item["history_path"]:
                    history = Path(item["history_path"]).resolve()
                    if history.is_relative_to(source):
                        item["history_path"] = str(destination / history.relative_to(source))
            manifest.pop("snapshot_mechanisms", None)
        manifest["config"]["output"] = str(destination)
        # Package working copies stay bound to C. Native snapshot clients use the prior derivative receipt identity.
        manifest.setdefault("snapshot", {})["generation"] = head["generation"] if head else destination.name
        option_key = "scoring" if operation == "score" else "figure"
        if options is not None:
            manifest["config"][option_key] = options
        atomic_json(destination / "manifest.json", manifest)
        if operation == "score":
            original = manifest["config"].get("scoring", {})
            scoring = original if options is None else options
            evaluation = offline_evaluation(manifest, experiments, cases, results, scoring)
            atomic_json(destination / "evaluation.json", evaluation)
            export_results({"output": str(destination), "evaluation": evaluation, "cases": cases})
        else:
            figure = manifest["config"].get("figure", {}) if options is None else options
            render_figures(experiments, {"cases": cases, "results": results},
                           {**figure, "output": str(destination / "figures"),
                            "_offline": head is not None, "_generation": manifest["snapshot"]["generation"]})
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise

