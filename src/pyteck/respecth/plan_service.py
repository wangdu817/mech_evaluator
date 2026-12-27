"""Compile and accept immutable run plans at the headless service boundary."""
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
import json
import math
from pathlib import Path
import platform
from threading import Lock

import cantera as ct
import numpy as np
import scipy

from .backend_identity import model_instance, solver_identity
from .case_reuse import engine_identity, relaxed_candidates, reuse_successful_cases
from .cases import build_cases, ensure_unique_case_ids
from .models import RunConfig, case_from_dict, digest, file_hash, result_from_dict
from .plan_inputs import FrozenFile, FrozenInputs, freeze_prepared, prepare_frozen
from .reader import parse_experiment
from .scope_selector import RowRef, SelectorMismatch, resolve_rows, row_ref


def _json(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)


def _wire(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _wire(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_wire(item) for item in value]
    return value


@dataclass(frozen=True)
class CacheRecord:
    """Evidence supplied by the cache reader for one exact case identity."""

    action: str
    origin: str
    reason: str = ""
    evidence: str = ""

    def __post_init__(self):
        if self.action not in {"H", "F"} or not self.origin:
            raise ValueError("CacheRecord requires action H or F and an origin")


@dataclass(frozen=True)
class PlanTask:
    task_id: str
    case_id: str
    model_instance_id: str
    simulation_id: str
    experiment_id: str
    mechanism_id: str
    backend: str
    kind: str
    role: str
    source_rows: tuple[RowRef, ...]
    anchor_rows: tuple[RowRef, ...]
    missing_predecessor: tuple[RowRef, ...]
    predecessor: str | None
    _case_json: str = field(repr=False)
    action: str = "Q"
    reason: str = "New solve"
    cache_origin: str | None = None
    cache_evidence: str | None = None
    cache_reuse: dict | None = None

    @property
    def targets(self):
        return tuple(json.loads(self._case_json)["targets"])

    @property
    def condition_si(self):
        return json.loads(self._case_json)["condition"]

    @property
    def effective_settings(self):
        return json.loads(self._case_json)["config"]

    def case(self, preparation_root=None):
        """Return a fresh worker payload, rooted at materialized plan artifacts."""
        data = json.loads(self._case_json)
        if preparation_root is not None:
            root = Path(preparation_root).resolve()
            model = data["mechanism"]
            model["path"] = str(root / model["path"])
            native = model["provenance"].get("backend_inputs", {}).get("chemkin", {})
            for key in ("chem", "therm", "tran"):
                if key in native:
                    native[key]["path"] = str(root / native[key]["path"])
        return case_from_dict(data)

    def to_dict(self):
        record = vars(self).copy()
        record.pop("_case_json")
        case = json.loads(self._case_json)
        for name in ("source_rows", "anchor_rows", "missing_predecessor"):
            record[name] = [asdict(row) for row in record[name]]
        record.update(targets=case["targets"], condition_si=case["condition"],
                      effective_settings=case["config"])
        return _wire(record)


@dataclass(frozen=True)
class SubmitRequest:
    plan_id: str
    config_digest: str
    expected_revision: int
    edit_seq: int
    idempotency_key: str


@dataclass(frozen=True)
class RunPlan:
    plan_id: str
    config_digest: str
    expected_revision: int
    edit_seq: int
    simulation_id: str
    runtime_digest: str
    _runtime_json: str = field(repr=False)
    inputs: FrozenInputs = field(repr=False)
    artifacts: tuple[FrozenFile, ...] = field(repr=False)
    tasks: tuple[PlanTask, ...]
    scopes: tuple[tuple[str, str, str, tuple[RowRef, ...]], ...]
    warnings: tuple[str, ...]
    force: bool = False

    def request(self, idempotency_key):
        return SubmitRequest(self.plan_id, self.config_digest, self.expected_revision,
                             self.edit_seq, idempotency_key)

    def difference(self, previous):
        """Return task membership, action and grouped count changes since a prior plan."""
        old = {task.task_id: task for task in previous.tasks}
        new = {task.task_id: task for task in self.tasks}
        membership = {"added": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys()),
                      "changed": [{"task_id": key, "before": old[key].action, "after": new[key].action,
                                   "old_cache_origin": old[key].cache_origin, "cache_origin": new[key].cache_origin}
                                  for key in sorted(old.keys() & new.keys())
                                  if (old[key].action, old[key].cache_origin, old[key].cache_evidence) !=
                                     (new[key].action, new[key].cache_origin, new[key].cache_evidence)]}
        fields = ("simulation_id", "backend", "mechanism_id", "experiment_id")
        before, after = [{tuple(group[key] for key in fields): group for group in plan.to_dict()["groups"]}
                         for plan in (previous, self)]
        metrics = ("selected_rows", "observations", "dense_coordinates", "T", "H", "F", "B", "Q")
        changes = []
        for key in sorted(before.keys() | after.keys()):
            delta = {metric: after.get(key, {}).get(metric, 0) - before.get(key, {}).get(metric, 0)
                     for metric in metrics}
            if any(delta.values()):
                changes.append({**dict(zip(fields, key)), **delta})
        return {**membership, "groups": changes}

    def to_dict(self):
        """Export plan metadata without writing to the preview or output directory."""
        groups = {(backend, mechanism, experiment): Counter(
            selected_rows=len(rows), observations=0, dense_coordinates=0, T=0, H=0, F=0, B=0, Q=0)
            for backend, mechanism, experiment, rows in self.scopes}
        for task in self.tasks:
            counts = groups[task.backend, task.mechanism_id, task.experiment_id]
            counts["T"] += 1
            counts[task.action] += 1
            targets = task.targets
            counts["observations"] += sum(len(target["point_indices"]) for target in targets)
            counts["dense_coordinates"] += len({target["coordinate"] for target in targets
                                                if target["role"] == "plotting"})
        totals = dict.fromkeys(("selected_rows", "observations", "dense_coordinates", "T", "H", "F", "B", "Q"), 0)
        for counts in groups.values():
            for key in totals:
                totals[key] += counts[key]
        return {"plan_id": self.plan_id, "config_digest": self.config_digest, "edit_seq": self.edit_seq,
                "expected_revision": self.expected_revision, "simulation_id": self.simulation_id,
                "runtime_digest": self.runtime_digest, "runtime": json.loads(self._runtime_json), "force": self.force,
                "inputs": [item.descriptor() for item in self.inputs.files],
                "artifacts": [item.descriptor() for item in self.artifacts],
                "tasks": [task.to_dict() for task in self.tasks], "warnings": list(self.warnings),
                "groups": [{"simulation_id": self.simulation_id, "backend": backend,
                            "mechanism_id": mechanism, "experiment_id": experiment, **counts}
                           for (backend, mechanism, experiment), counts in groups.items()],
                "totals": totals}


@dataclass(frozen=True)
class Submission:
    plan: RunPlan
    solve_tasks: tuple[PlanTask, ...]
    cache_hits_added: tuple[str, ...]


class PlanConflict(ValueError):
    status = 409

    def __init__(self, code, differences):
        self.code = code
        self.differences = tuple(differences)
        super().__init__(f"409 {code}")

    def to_dict(self):
        return {"status": self.status, "code": self.code,
                "differences": json.loads(_json(self.differences))}


def _config(config):
    # Revalidate even directly constructed dataclasses and detach mutable drafts.
    return RunConfig.from_dict(config.to_dict())


def _config_digest(config):
    data = config.to_dict()
    for key in ("figure", "scoring"):
        data.pop(key)
    solver = data["solver"]
    solver.pop("_backend_runtime", None)
    return digest(data)


def _runtime(config, *, probe=True):
    settings = {k: v for k, v in config.solver.items() if k != "_backend_runtime"}
    if settings["backend"] == "chemkin" and probe:
        from .backends.environment import doctor

        runtime = doctor(settings["chemkin"])
        if not runtime.get("available"):
            raise ValueError(f"Chemkin precheck failed [{runtime.get('reason_code')}]: {runtime.get('reason')}")
        settings["_backend_runtime"] = runtime
    source = Path(__file__).parent
    # Supplement the inherited engine identity with the T04 grid and selection code.
    versions = {"backend": settings["backend"], "cantera": ct.__version__, "numpy": np.__version__,
                "scipy": scipy.__version__, "python": platform.python_version(),
                "engine": engine_identity(),
                "planner": {name: file_hash(source / name) for name in
                            ("plan_service.py", "plan_inputs.py", "scope_selector.py",
                             "profile_inputs.py", "grid_controls.py")}}
    backend = solver_identity(settings)
    versions["backend_fingerprint"] = backend["backend_fingerprint"]
    if "_backend_runtime" in settings:
        versions["installation"] = settings["_backend_runtime"].get("installation")
    return settings, versions


def _compare(before, after, field=""):
    if isinstance(before, dict) and isinstance(after, dict):
        return [entry for key in sorted(before.keys() | after.keys()) for entry in
                _compare(before.get(key), after.get(key), f"{field}.{key}" if field else key)]
    if before == after:
        return []
    return [{"field": field, "expected": before, "actual": after}]


def _cache_reader(config):
    from .recovery import accepts_exact_result, completed_result, latest_dispatch_results
    from .workload import accepts_cached, cached_result

    output = Path(config.output)
    manifests = [Path(path) / "manifest.json" for path in config.reuse_results]
    for directory in ("saved-batches", "rerun-backups", "recovery-backups"):
        manifests.extend(sorted((output / directory).glob("*/manifest.json")))
    reusable = {}
    for path in dict.fromkeys(manifests):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["status"] == "running":
                continue
            for item in data["results"]:
                record = result_from_dict(completed_result(item))
                if record.status == "success":
                    reusable.setdefault(record.case_id, (record, str(path.parent)))
        except (OSError, KeyError, TypeError, ValueError):
            continue

    dispatches = latest_dispatch_results(output)

    def read(task):
        case = task.case()
        result = cached_result(case, output, reusable, dispatches=dispatches)
        if result and result.status == "success" and not accepts_exact_result(case, result):
            return None
        if result and result.status == "indeterminate":
            return CacheRecord("F", "reconciliation", "Pending reconciliation", digest(asdict(result)))
        if not accepts_cached(result, config.retry_failed):
            return None
        action = "H" if result.status == "success" else "F"
        origin = result.metadata.get("reused_from") or str(output / "cache" / f"{task.case_id}.json")
        try:
            history = file_hash(result.history_path) if result.history_path else None
        except OSError:
            return None
        return CacheRecord(action, origin, result.reason, digest({"result": asdict(result), "history": history}))

    return read


def _partition(tasks, config, cache_lookup, force):
    read = (lambda task: None) if force else cache_lookup or _cache_reader(config)
    decided = {}
    # Sorting below compilation time ensures every predecessor appears before its dependent.
    for task in tasks:
        base = replace(task, action="Q", reason="New solve", cache_origin=None, cache_evidence=None)
        case = json.loads(task._case_json)
        prior = decided.get(task.predecessor)
        if case["issues"]:
            base = replace(base, action="B", reason="; ".join(case["issues"]))
        elif prior is not None and prior.action in {"B", "F"}:
            base = replace(base, action="B", reason=f"Predecessor {prior.task_id} is {prior.action}")
        else:
            record = read(base)
            if record:
                if not isinstance(record, CacheRecord):
                    raise TypeError("cache_lookup must return CacheRecord or None")
                base = replace(base, action=record.action,
                               reason=record.reason or ("Cache history checked" if record.action == "H" else "Retained failure"),
                               cache_origin=record.origin, cache_evidence=record.evidence)
        decided[task.task_id] = base
    return tuple(decided.values())


def _ordered_tasks(tasks):
    remaining = {task.task_id: task for task in tasks}
    followers = {}
    ready = []
    for task in tasks:
        if task.predecessor is None:
            ready.append(task)
        elif task.predecessor in remaining:
            followers.setdefault(task.predecessor, []).append(task)
        else:
            raise ValueError(f"Missing planned predecessor: {task.predecessor}")
    if len(remaining) != len(tasks):
        raise ValueError("Duplicate task ID")
    for task in ready:
        ready.extend(followers.get(task.task_id, ()))
    if len(ready) != len(tasks):
        raise ValueError("Cyclic continuation plan")
    return ready


def _compile(config, *, edit_seq, expected_revision, simulation_id, cache_lookup, force, binding=None):
    selector = config.selector
    selections = {entry["path"]: entry for entry in selector["datasets"]} if selector is not None else {}
    datasets = tuple(selections) if selector is not None else tuple(config.datasets)
    if len(datasets) != len(set(datasets)):
        raise ValueError("Same experiment selected more than once")
    mechanisms = [entry for entry in config.mechanisms
                  if selector is None or entry["id"] in selector["mechanisms"]]
    active = any(selections[path]["groups"] and any(selections[path]["groups"].values())
                 for path in datasets) if selector is not None else bool(datasets)
    snapshot = FrozenInputs.capture(datasets, mechanisms if active else ())
    blobs = {item.path: item for item in snapshot.files}
    experiments, row_scope = [], {}
    for path in datasets:
        entry = selections.get(path)
        if entry is not None and blobs[path].sha256 != entry["sha256"]:
            raise SelectorMismatch(f"Selector SHA-256 differs for {path}", path=path,
                                   expected=entry["sha256"], actual=blobs[path].sha256)
        experiment = parse_experiment(path, blobs[path].payload)
        if experiment.id in row_scope:
            raise ValueError("Same experiment selected more than once")
        experiments.append(experiment)
        row_scope[experiment.id] = resolve_rows(experiment, entry)
    settings, runtime = _runtime(config, probe=active and bool(mechanisms))
    effective = replace(config, solver=settings, mechanisms=mechanisms)
    runtime_digest = digest(runtime)
    config_digest = _config_digest(config)
    scopes = tuple((settings["backend"], mechanism["id"], experiment.id, tuple(
        row_ref(experiment, group, index) for group, indices in row_scope[experiment.id].items()
        for index in sorted(indices))) for mechanism in mechanisms for experiment in experiments)
    artifacts, cases, provenance, warnings, models = {}, [], {}, [], {}
    if active and mechanisms:
        with prepare_frozen(snapshot, mechanisms, effective) as (directory, prepared):
            for entry, model in zip(mechanisms, prepared):
                grid = entry.get("grid", effective.grid)
                compiled, messages = build_cases(experiments, replace(effective, grid=grid), [model],
                                                 row_scope=row_scope, case_rows=provenance)
                cases.extend(compiled)
                warnings.extend(messages)
            ensure_unique_case_ids(cases)
            models = {model.id: freeze_prepared(model, directory, artifacts) for model in prepared}
    # Bind the effective case to the plan before issuing task IDs. The
    # requested ID and changed tolerances travel with the cache receipt.
    cached = {}
    if not force and cache_lookup is None:
        matches = relaxed_candidates(cases, effective)
        if matches:
            requested = cases
            cases = reuse_successful_cases(cases, effective, cached, matches=matches)
            provenance = {actual.id: provenance[original.id] for original, actual in zip(requested, cases)}
            ensure_unique_case_ids(cases)
    ids = {case.id: digest({"simulation": simulation_id, "case": case.id}) for case in cases}
    tasks = []
    for case in cases:
        backend = case.config["backend"]
        model = models[case.mechanism.id]
        model_id, _ = model_instance(replace(case, mechanism=model))
        source, anchors, missing = provenance[case.id]
        tasks.append(PlanTask(ids[case.id], case.id, model_id, simulation_id, case.experiment_id,
                              model.id, backend, case.kind, case.role, source, anchors, missing,
                              ids[case.predecessor] if case.predecessor else None,
                              _json(asdict(replace(case, mechanism=model))),
                              cache_reuse=cached[case.id][0].metadata["cache_reuse"] if case.id in cached else None))
    tasks = _partition(_ordered_tasks(tasks), config, cache_lookup, force)
    if any(task.cache_reuse and task.action != "H" for task in tasks):
        raise ValueError("A relaxed cache source changed during plan compilation")
    plan_id = digest({"simulation": simulation_id, "config": config_digest, "edit_seq": edit_seq,
                      "revision": expected_revision, "runtime": runtime_digest, "force": force,
                      "binding": binding,
                      "inputs": [item.descriptor() for item in snapshot.files],
                      "references": [asdict(ref) for ref in snapshot.references],
                      "artifacts": [item.descriptor() for item in artifacts.values()],
                      "tasks": [task.to_dict() for task in tasks]})
    plan = RunPlan(plan_id, config_digest, expected_revision, edit_seq, simulation_id, runtime_digest,
                   _json(runtime), snapshot, tuple(artifacts.values()), tasks, scopes,
                   tuple(dict.fromkeys(warnings)), force)
    return plan, runtime


def _counter(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")


def compile_plan(config, *, edit_seq, expected_revision, simulation_id="default", cache_lookup=None, force=False):
    """Standalone read-only compilation for a caller's applied draft."""
    _counter(edit_seq, "edit_seq")
    _counter(expected_revision, "expected_revision")
    plan, _ = _compile(_config(config), edit_seq=edit_seq, expected_revision=expected_revision,
                       simulation_id=simulation_id, cache_lookup=cache_lookup, force=force)
    return plan


class PlanService:
    """One simulation's in-process validation/write transaction.

    T05 can persist the draft, immutable plan, receipt and outbox in its owning
    transaction. In T04 appending a receipt is the acceptance point.
    """

    def __init__(self, *, simulation_id="default", cache_lookup=None):
        self._lock = Lock()
        self._simulation_id = simulation_id
        self._cache_lookup = cache_lookup
        self._draft = None
        self._plans = {}
        self._receipts = {}
        self._accepted_plans = set()

    @classmethod
    def restore(cls, state, *, simulation_id):
        """Restore private data inside the owning workspace transaction."""
        service = cls(simulation_id=simulation_id)
        draft = state.get("draft")
        if draft:
            config, sequence, revision = draft
            service._draft = RunConfig.from_dict(config), sequence, revision
        # Plan bodies are decoded on demand, rather than for every edit.
        service._plans = state.get("plans", {}).copy()
        service._accepted_plans = set(state.get("accepted", ()))
        return service

    def persistent_state(self):
        if self._draft:
            config, sequence, revision = self._draft
            draft = [config.to_dict(), sequence, revision]
        else:
            draft = None
        plans = {key: ([_store_plan(record[0]), record[1], record[2].to_dict()]
                       if isinstance(record, tuple) else record)
                 for key, record in self._plans.items()}
        return {"draft": draft, "plans": plans, "accepted": sorted(self._accepted_plans)}

    def plan(self, plan_id):
        record = self._plans.get(plan_id)
        if record is None:
            raise PlanConflict("PlanStale", [{"field": "plan_id", "actual": plan_id}])
        if isinstance(record, list):
            plan, runtime, config = record
            return _load_plan(plan), runtime, RunConfig.from_dict(config)
        return record

    @property
    def submissions(self):
        with self._lock:
            return tuple(receipt for _, receipt in self._receipts.values())

    def apply(self, config, *, edit_seq, revision):
        _counter(edit_seq, "edit_seq")
        _counter(revision, "revision")
        config = _config(config)
        with self._lock:
            if self._draft:
                current, current_seq, current_revision = self._draft
                if edit_seq < current_seq or (edit_seq == current_seq
                                              and current.to_dict() != config.to_dict()):
                    raise PlanConflict("PlanStale", [{"field": "edit_seq", "expected": current_seq,
                                                      "actual": edit_seq},
                                                     *_compare(current.to_dict(), config.to_dict(), "config")])
                if revision < current_revision:
                    raise PlanConflict("RevisionConflict", [{"field": "expected_revision",
                                                            "expected": current_revision, "actual": revision}])
            self._draft = config, edit_seq, revision

    def preview(self, *, force=False, binding=None):
        with self._lock:
            if self._draft is None:
                raise ValueError("Apply a draft before checking its plan")
            draft = self._draft
        config, edit_seq, revision = draft
        plan, runtime = _compile(config, edit_seq=edit_seq, expected_revision=revision,
                                 simulation_id=self._simulation_id, cache_lookup=self._cache_lookup, force=force, binding=binding)
        with self._lock:
            if self._draft[1:] != draft[1:]:
                current_seq, current_revision = self._draft[1:]
                if edit_seq != current_seq:
                    raise PlanConflict("PlanStale", _compare(edit_seq, current_seq, "edit_seq"))
                raise PlanConflict("RevisionConflict", _compare(revision, current_revision, "expected_revision"))
            self._plans[plan.plan_id] = plan, runtime, config
        return plan

    def submit(self, request):
        _counter(request.edit_seq, "edit_seq")
        _counter(request.expected_revision, "expected_revision")
        if not isinstance(request.idempotency_key, str) or not request.idempotency_key:
            raise ValueError("Submit requires an idempotency key")
        with self._lock:
            previous = self._receipts.get(request.idempotency_key)
            if previous:
                original, receipt = previous
                if request != original:
                    raise PlanConflict("IdempotencyConflict", _compare(asdict(original), asdict(request)))
                return receipt
            record = self._plans.get(request.plan_id)
            if record is None or request.plan_id in self._accepted_plans:
                raise PlanConflict("PlanStale", [{"field": "plan_id", "actual": request.plan_id,
                                                  "reason": "unknown plan" if record is None else "already accepted"}])
            plan, runtime, original_config = self.plan(request.plan_id)
            config, edit_seq, revision = self._draft
            differences = _compare(plan.edit_seq, edit_seq, "edit_seq")
            differences += _compare(plan.edit_seq, request.edit_seq, "request.edit_seq")
            differences += _compare(plan.config_digest, request.config_digest, "request.config_digest")
            if plan.config_digest != _config_digest(config):
                differences += _compare(original_config.to_dict(), config.to_dict(), "config")
            if config.solver["backend"] != runtime["backend"]:
                differences += _compare(runtime["backend"], config.solver["backend"], "runtime.backend")
            if differences:
                raise PlanConflict("PlanStale", [*differences, *plan.inputs.differences()])
            tasks = _partition(plan.tasks, config, self._cache_lookup, plan.force)
            added = []
            for before, after in zip(plan.tasks, tasks):
                if before.action == "Q" and after.action == "H":
                    added.append(after.task_id)
                else:
                    differences += _compare(
                        (before.action, before.cache_origin, before.cache_evidence),
                        (after.action, after.cache_origin, after.cache_evidence),
                        f"cache.{before.task_id}")
            try:
                _, current_runtime = _runtime(config, probe=bool(plan.artifacts))
                differences += _compare(runtime, current_runtime, "runtime")
            except (OSError, ValueError) as error:
                differences.append({"field": "runtime", "actual": None, "reason": str(error)})
            # Check bytes after cache and runtime providers, immediately before
            # committing the receipt referencing the immutable input snapshot.
            differences += plan.inputs.differences()
            if differences:
                raise PlanConflict("PlanStale", differences)
            versions = _compare(plan.expected_revision, request.expected_revision, "request.expected_revision")
            versions += _compare(plan.expected_revision, revision, "expected_revision")
            if versions:
                raise PlanConflict("RevisionConflict", versions)
            accepted = replace(plan, tasks=tasks)
            receipt = Submission(accepted, tuple(task for task in tasks if task.action == "Q"), tuple(added))
            self._receipts[request.idempotency_key] = request, receipt
            self._accepted_plans.add(request.plan_id)
            return receipt



def _store_plan(plan):
    from base64 import b64encode

    def file_data(blob):
        return {"path": blob.path, "sha256": blob.sha256,
                "payload": b64encode(blob.payload).decode("ascii")}

    record = asdict(plan)
    record["inputs"]["files"] = [file_data(blob) for blob in plan.inputs.files]
    record["artifacts"] = [file_data(blob) for blob in plan.artifacts]
    return record


def _load_task(task):
    fields = {name: tuple(RowRef(**row) for row in task[name])
              for name in ("source_rows", "anchor_rows", "missing_predecessor")}
    return PlanTask(**{**task, **fields})


def _load_plan(record):
    from base64 import b64decode
    from .plan_inputs import Reference

    def file_data(blob):
        return FrozenFile(blob["path"], blob["sha256"], b64decode(blob["payload"], validate=True))

    inp = record["inputs"]
    tasks = tuple(map(_load_task, record["tasks"]))
    scopes = tuple((backend, mechanism, experiment, tuple(RowRef(**row) for row in rows))
                   for backend, mechanism, experiment, rows in record["scopes"])
    return RunPlan(**{**record, "scopes": scopes, "tasks": tasks,
                      "warnings": tuple(record["warnings"]),
                      "inputs": FrozenInputs(tuple(map(file_data, inp["files"])),
                                             tuple(Reference(**ref) for ref in inp["references"])),
                      "artifacts": tuple(map(file_data, record["artifacts"]))})
