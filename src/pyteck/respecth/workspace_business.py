"""Built-in, durable workspace operations for native clients."""
from collections import OrderedDict
from copy import deepcopy
from dataclasses import asdict
from functools import partial
import json
from pathlib import Path
import re
from threading import Event, Lock, Thread
import time
import uuid

from .models import RunConfig, digest
from .plan_service import PlanService, SubmitRequest
from .workspace_access import contained, relative_ref, service_writer
from .workspace_events import REPLAY_EVENTS, freeze_json
from .workspace_protocol import MAX_BODY, Request, WorkspaceError, decode, encode, identifier, public_data

_OPERATIONS = {"start", "resume", "retry_failed", "recompute"}
_ACTIVE = {"accepted", "dispatching", "running", "scoring", "plotting"}
_SCOPE_CACHE_BYTES = 8 * MAX_BODY
_SCOPE_CACHE_ENTRIES = 128


def invalid(field, reason):
    raise WorkspaceError("InvalidValue", phase="validation", field=field, reason=reason)


def payload(request, required=(), optional=()):
    data = request.params["payload"]
    if not set(required) <= data.keys() <= set(required) | set(optional):
        invalid("payload", "Payload fields do not match the method contract")
    return data


def number(value, field):
    if type(value) is not int or value < 0:
        invalid(field, "Expected a nonnegative integer")
    return value


def ident(value, field):
    if not identifier(value):
        invalid(field, "Expected an object identifier")
    return value


def conflict(code, field, expected, actual, phase="plan"):
    raise WorkspaceError(code, phase=phase, field=field,
                         differences=[{"field": field, "expected": expected, "actual": actual}])


def page(items, version, options, *, project=lambda value: value, budget=MAX_BODY - 2048,
         projected=False, max_limit=256):
    limit = options.get("limit", 256)
    if type(limit) is not int or not 1 <= limit <= max_limit:
        invalid("limit", f"Page limit must be between 1 and {max_limit}")
    cursor = options.get("cursor")
    offset = 0
    if cursor is not None:
        match = re.fullmatch(r"([0-9a-f]{64})\.([0-9]{1,12})", cursor) if isinstance(cursor, str) else None
        if not match or match[1] != version:
            raise WorkspaceError("SnapshotRequired", phase="pagination", field="cursor", retryable=True)
        offset = int(match[2])
        if offset >= len(items):
            invalid("cursor", "Cursor offset is out of range")
    selected = []
    for item in items[offset:offset + limit]:
        safe = item if projected else public_data(project(item))
        budget -= len(encode(safe)) + 1
        if budget < 0:
            if not selected:
                raise WorkspaceError("PayloadTooLarge", phase="pagination", field="items")
            break
        selected.append(safe)
    end = offset + len(selected)
    return {"version": version, "items": selected, "total": len(items),
            "next_cursor": f"{version}.{end}" if end < len(items) else None}


def _selected_draft_rows(config, selector, scope):
    """Recover exact RowRefs from the registered scope without rereading input files."""
    roots = dict(zip(config["datasets"], scope.get("root", ()), strict=True))
    rows, seen = [], set()
    for entry in selector["datasets"]:
        root = roots[entry["path"]]
        input_id = root["id"]
        groups = scope.get(input_id, ())
        group_ids = {group["id"] for group in groups}
        if (input_id in seen or len(groups) != len(group_ids)
                or not input_id.startswith(entry["sha256"][:16] + "-")):
            raise WorkspaceError("SelectorMismatch", phase="draft", field="selector",
                                 reason="Dataset or digest differs from the registered scope")
        seen.add(input_id)
        for group_id, indices in entry["groups"].items():
            group_key = digest((input_id, group_id))
            if group_key not in group_ids:
                raise WorkspaceError("SelectorMismatch", phase="draft", field="selector",
                                     reason="A selected group is absent from the registered scope")
            wanted = set(indices)
            for physical in scope.get(group_key, ()):
                for leaf in scope.get(physical["id"], ()):
                    row = leaf["row"]
                    if (row["point_index"] in wanted and row["input_id"] == input_id
                            and row["sha256"] == entry["sha256"] and row["group_id"] == group_id):
                        rows.append(row)
                        wanted.remove(row["point_index"])
            if wanted:
                raise WorkspaceError("SelectorMismatch", phase="draft", field="selector",
                                     reason="A selected row differs from the registered scope")
    return sorted(rows, key=lambda row: (row["input_id"], row["sha256"], row["group_id"], row["point_index"]))


def _scope_counts(scope, draft):
    """Return exact counts independent of how many ancestor nodes fit in a frame."""
    selector = draft[0].get("selector") if draft else None
    known = selector is not None
    selected = {tuple(row[name] for name in ("input_id", "sha256", "group_id", "point_index"))
                for row in _selected_draft_rows(draft[0], selector, scope)} if known else set()
    nodes, first_parent, viewport_ids = [], None, []

    def visit(node, parent):
        nonlocal first_parent
        node_id = node["id"]
        children = scope.get(node_id, ())
        entry = {name: node[name] for name in ("id", "kind", "label")}
        entry.update(parent_id=parent, child_count=len(children))
        nodes.append(entry)
        if node["kind"] == "physical":
            total, checked = len(children), 0
            for offset, child in enumerate(children if selected else ()):
                row = child["row"]
                key = (row["input_id"], row["sha256"], row["group_id"], row["point_index"])
                if key in selected:
                    checked += 1
                    if first_parent is None and offset < 32:
                        viewport_ids.append(child["id"])
            if total and first_parent is None:
                first_parent = node_id
        else:
            total, checked = 0, 0
            for child in children:
                child_total, child_checked = visit(child, node_id)
                total += child_total
                checked += child_checked
        entry.update(total=total, selected=checked if known else None)
        return total, checked

    visit({"id": "root", "kind": "root", "label": ""}, None)
    return {"nodes": nodes, "selection_state": "known" if known else "unknown",
            "first_parent_id": first_parent, "viewport_selected_ids": viewport_ids if known else None}


def ids(record):
    return {name: record[name] for name in
            ("project_id", "simulation_id", "plan_id", "run_id", "attempt_id")}


def attempt_head(record):
    return public_data({**ids(record), **{name: record.get(name) for name in
                        ("receipt_ref", "phase", "operation", "totals", "indeterminate",
                         "submitted", "committed", "reason", "log_ref", "result_generation")}})


def result_head(record):
    names = ("result_id", "generation", "completeness", "case_count", "scope", "capabilities",
             "status", "run_id", "plan_id", "plan_digest", "capability_reasons", "pending_cases", "analysis_modes")
    out = {name: record[name] for name in names if name in record}
    if record.get("package_head"):
        source = record["package_head"]
        out["file_count"] = len(source["files"])
        out["origins"] = source["origins"][:16]
    reasons = {}
    for name, reason in out.get("capability_reasons", {}).items():
        if reason and "files" in reason:
            reason = {**reason, "file_count": len(reason["files"]), "files": reason["files"][:16]}
        reasons[name] = reason
    if reasons:
        out["capability_reasons"] = reasons
    modes = out.get("analysis_modes")
    if modes:
        out["analysis_modes"] = {**modes, "stored_matrices": modes["stored_matrices"][:16]}
    return public_data(out)


class WorkspaceBusiness:
    def __init__(self, service):
        self.service = service
        self.root = service.identity.path
        self.work = service.identity.state_dir / "artifacts"
        self.workers = {}
        self.workers_lock = Lock()
        self.scope_cache = OrderedDict()
        self.scope_cache_lock = Lock()
        self.scope_cache_bytes = 0
        self.ending = False
        self._recover()

    def methods(self, method_type):
        reads = {
            "scope.page": self.scope_page, "scope.summary": self.scope_summary, "plan.page": self.plan_page,
            "draft.status": self.draft_status, "draft.selection.page": self.draft_selection_page,
            "grid.settings": self.grid_settings, "grid.preview": self.grid_preview,
            "solver.settings": self.solver_settings, "solver.doctor": self.solver_doctor,
            "solver.preview": self.solver_preview,
            "result.slice": self.result_slice, "result.compare": self.result_compare,
            "result.inspect": self.result_inspect, "result.files": self.result_files,
            "attempt.status": self.attempt_status, "receipt.get": self.receipt_get,
            "session.preview": self.session_preview,
            "project.open": self.project_open, "settings.preview": self.settings_preview,
            "settings.export": self.settings_export, "scratch.preflight": self.scratch_preflight,
            "archive.preview": self.archive_preview,
        }
        writes = {
            "draft.part": self.draft_part, "draft.apply": self.draft_apply,
            "plan.check": self.plan_check, **{f"run.{name}": self.run for name in _OPERATIONS},
            "attempt.cancel": self.control, "attempt.skip": self.control,
            "project.save": self.project_save, "project.rename": self.project_rename,
            "project.update": self.project_update, "project.save_as": self.project_save_as,
            "simulation.save": self.simulation_save, "archive.import": self.archive_import,
            "archive.export": self.archive_export,
            "resource.register": self.resource_register, "result.open": self.result_open,
            "result.import": self.result_open, "result.export": self.result_export,
            "result.attach": self.result_attach, "result.new_draft": self.result_new_draft,
            "result.score": self.result_derive,
            "result.redraw": self.result_derive, "result.combine": self.result_combine,
            "workspace.stop_idle": self.stop_idle,
            "cache.cleanup": self.cache_cleanup, "session.cleanup": self.session_cleanup,
        }
        return {**{name: method_type(handler) for name, handler in reads.items()},
                **{name: method_type(self._writer(handler), mutating=True)
                   for name, handler in writes.items()}}

    def _writer(self, handler):
        def run(request, txn):
            with service_writer(self.root):
                if self.ending or txn.state.get("stopping"):
                    raise WorkspaceError("ServiceUnavailable", retryable=True)
                try:
                    return handler(request, txn)
                except (KeyError, TypeError, AttributeError) as error:
                    raise WorkspaceError("InvalidValue", phase=request.method.split(".")[0],
                                         field="payload", reason="Invalid payload structure") from error
                except OSError as error:
                    raise WorkspaceError("NotAvailable", phase=request.method.split(".")[0],
                                         field="resource", reason=public_data(str(error))) from error
        return run

    def _internal(self, method, handler):
        ref = uuid.uuid4().hex
        params = dict.fromkeys(("project_id", "simulation_id", "plan_id", "run_id", "attempt_id"))
        params.update(request_id=ref, idempotency_key=ref)
        return self.service.journal.commit("service", Request(method, params), handler)

    def _recover(self):
        def update(request, txn):
            txn.state.pop("stopping", None)
            for record in txn.state.get("attempts", {}).values():
                if record["phase"] in _ACTIVE:
                    record.update(phase="indeterminate", reason="Service restarted before terminal receipt")
                    txn.emit("AttemptNeedsReconciliation", phase="recovery", **ids(record))
            return {}

        state = self.service.journal.snapshot()["state"]
        if state.get("stopping") or any(x["phase"] in _ACTIVE for x in state.get("attempts", {}).values()):
            self._internal("service.reconcile", update)

    def tls_rotated(self):
        self.service.journal.append_event("CertificateRotated", phase="transport", retryable=True)

    def snapshot(self, state, watermark):
        from .project_repository import list_projects

        projects = list_projects(self.root)
        current = next((p for p in projects if p["project_id"] == state.get("current_project")), None)
        if current is None and projects:
            current = projects[0]
        project = current["project_id"] if current else None
        sims = [sim for sim in state.get("simulations", {}).values() if sim["project_id"] == project]
        attempts = state.get("attempts", {}).values()
        active = [x for x in attempts if x["phase"] in _ACTIVE]
        unresolved = [x for x in attempts if x["phase"] == "indeterminate" or x.get("indeterminate", 0)]
        results = list(state.get("results", {}).values())
        return public_data({
            "schema_version": 1,
            "current_project": ({key: current[key] for key in
                                 ("project_id", "name", "logical_revision", "latest_revision")} if current else None),
            "simulations": [{"project_id": sim["project_id"], "simulation_id": sim["simulation_id"],
                             "edit_seq": sim["edit_seq"], "expected_revision": sim["revision"],
                             "logical_revision": sim["logical_revision"], "plan_id": sim.get("latest_plan"),
                             "scope_version": sim["scope_version"], "draft_ref": sim["draft_ref"],
                             "backend": (sim["planner"].get("draft") or [{}])[0]
                             .get("solver", {}).get("backend", "cantera")}
                            for sim in sims[:64]],
            "simulation_count": len(sims), "active_attempt_count": len(active),
            "active_attempts": [attempt_head(entry) for entry in active[:64]],
            "results": [result_head(entry) for entry in results[-32:]], "result_count": len(results),
            "attachments": state.get("attachments", {}).get(project, {"count": None}),
            "pending_reconciliation": [{"run_id": x["run_id"], "attempt_id": x["attempt_id"],
                                        "receipt_ref": x["receipt_ref"]} for x in unresolved[:64]],
            "pending_reconciliation_count": len(unresolved),
            "retention": {"events": REPLAY_EVENTS, "oldest_cursor": max(0, watermark - REPLAY_EVENTS),
                          "latest_event_seq": watermark},
            "permissions": {"write": not state.get("stopping", False)},
        })

    def _project_revision(self, project):
        if project is None:
            return None
        from .project_repository import _logical_revision, _project_dir

        marker = _project_dir(self.root, project) / "project.json"
        data = json.loads(marker.read_text(encoding="utf-8"))
        if data.get("project_id", marker.parent.name) != project:
            raise WorkspaceError("Forbidden", phase="project", field="project_id")
        return _logical_revision(data)

    def _simulation(self, request, state):
        project, sim = request.params["project_id"], request.params["simulation_id"]
        ident(sim, "simulation_id")
        revision = self._project_revision(project)
        saved = None
        if project is not None:
            from .project_repository import _project_dir, _read_metadata, _require_v3
            marker = _read_metadata(_project_dir(self.root, project) / "project.json")
            _require_v3(marker)
            saved = next((item for item in marker["simulations"] if item["simulation_id"] == sim), None)
        key = digest([project, sim])
        item = state.get("simulations", {}).get(key)
        if item is None:
            item = {"project_id": project, "simulation_id": sim, "revision": saved["revision"] if saved else 0,
                    "edit_seq": -1, "logical_revision": revision,
                    "saved_simulation_revision": saved["revision"] if saved else None}
        elif item["logical_revision"] != revision:
            item = {**item, "logical_revision": revision, "revision": item["revision"] + 1,
                    "saved_simulation_revision": saved["revision"] if saved else None, "latest_plan": None}
        return key, item

    @staticmethod
    def _require_revision(request, item, *, apply=False):
        expected = request.params["expected_revision"]
        if type(expected) is not int or expected != item["revision"]:
            conflict("RevisionConflict", "expected_revision", item["revision"], expected)
        if not apply and not item.get("planner"):
            invalid("simulation_id", "Apply a draft before checking a plan")
        if not apply and item.get("draft_revision", item["revision"]) != item["revision"]:
            conflict("RevisionConflict", "draft_revision", item["revision"], item["draft_revision"])

    @staticmethod
    def _edit_seq(options, sim, *, apply=False):
        seq = number(options["edit_seq"], "edit_seq")
        if seq < sim["edit_seq"] or (not apply and seq != sim["edit_seq"]):
            conflict("PlanStale", "edit_seq", sim["edit_seq"], seq)
        return seq

    def _resource(self, value, field, *, exists=False):
        path = contained(self.root, value, field=field, exists=exists)
        if path.is_relative_to(self.root / ".pyteck"):
            raise WorkspaceError("Forbidden", phase="resource", field=field)
        return path

    def _output(self, value):
        path = self._resource(value, "output")
        if path.relative_to(self.root).parts[0].casefold() in {"projects", "inputs"}:
            raise WorkspaceError("Forbidden", phase="resource", field="output")
        return path


    def _config(self, draft):
        if not isinstance(draft, dict) or draft.keys() != {"config"}:
            invalid("draft", "Expected a workspace-relative configuration")
        data = decode(encode(draft["config"]))
        if not isinstance(data, dict) or not {"datasets", "mechanisms", "output"} <= data.keys():
            invalid("draft.config", "Missing datasets, mechanisms or output")
        for field in ("datasets", "reuse_results", "mechanisms"):
            if not isinstance(data.get(field, []), list):
                invalid(f"draft.config.{field}", "Expected a list")
        for field in ("datasets", "reuse_results"):
            data[field] = [str(self._resource(name, field, exists=True)) for name in data.get(field, ())]
        data["output"] = str(self._output(data["output"]))
        data["dataset_configs"] = {str(self._resource(name, "dataset_configs", exists=True)): options
                                   for name, options in data.get("dataset_configs", {}).items()}
        for mechanism in data["mechanisms"]:
            if not isinstance(mechanism, dict) or "path" not in mechanism:
                invalid("mechanisms", "Mechanisms need an input reference")
            if set(mechanism) & {"prepared_dir", "provenance", "backend_inputs"}:
                invalid("mechanisms", "Prepared artifacts are assigned by L2")
            for field in ("path", "thermo", "transport"):
                if mechanism.get(field):
                    mechanism[field] = str(self._resource(mechanism[field], field, exists=True))
        if data.get("selector") is not None:
            for entry in data["selector"]["datasets"]:
                entry["path"] = str(self._resource(entry["path"], "selector", exists=True))
        solver = data.get("solver", {})
        if "_backend_runtime" in solver or any(name in solver.get("chemkin", {})
                                                for name in ("ansys_dir", "executable", "license")) or "location" in solver.get("chemkin_cli", {}):
            invalid("solver", "Runtime settings are assigned by the local service")
        if data.get("figure"):
            data["figure"].pop("output", None)
        return RunConfig.from_dict(data, self.root)

    @staticmethod
    def _scope(config):
        from .reader import load_experiment
        from .scope_selector import build_tree

        index = {"root": []}

        def insert(parent, node):
            record = {key: value for key, value in vars(node).items() if key not in {"children", "row"}}
            record.update(row=asdict(node.row) if node.row else None, child_count=len(node.children))
            index[parent].append(public_data(record))
            if node.children:
                index[node.id] = []
                for child in node.children:
                    insert(node.id, child)

        for path in config.datasets:
            insert("root", build_tree(load_experiment(path), config.dataset_configs.get(path)))
        return index

    def _draft_config(self, draft, sim, planner):
        if not isinstance(draft, dict) or "base_ref" not in draft:
            return draft
        if draft.keys() - {"base_ref", "rows", "mechanism_ids", "settings"}:
            invalid("draft", "Unexpected fields in selection delta")
        if not planner._draft or draft["base_ref"] != sim.get("draft_ref"):
            conflict("PlanStale", "base_ref", sim.get("draft_ref"), draft["base_ref"])
        from .reader import load_experiment
        from .scope_selector import RowRef, selector_from_rows
        from .workspace_entry import config_wire

        config = planner._draft[0]
        choices = draft["mechanism_ids"]
        if not isinstance(choices, list) or not set(choices) <= {m["id"] for m in config.mechanisms}:
            invalid("mechanism_ids", "Selection includes an unregistered mechanism")
        selected = [RowRef(**row) for row in draft["rows"]]
        experiments = [load_experiment(path) for path in config.datasets]
        selector = selector_from_rows(experiments, selected, choices)
        data = config.to_dict()
        settings = draft.get("settings", {})
        if not isinstance(settings, dict) or settings.keys() - {
                "solver", "solver_change", "grid", "grid_change", "figure", "scoring", "workers",
                "flame_workers", "task_timeout_seconds"}:
            invalid("settings", "Settings delta contains an unsupported field")
        if "grid_change" in settings:
            if "grid" in settings:
                invalid("grid_change", "Supply only one grid update")
            data = self._grid_change(config, settings["grid_change"]).to_dict()
            settings = {name: value for name, value in settings.items() if name != "grid_change"}
        if "solver_change" in settings:
            if "solver" in settings:
                invalid("solver_change", "Supply only one solver update")
            settings = {**settings, "solver": self._solver_change(config, settings["solver_change"])}
            del settings["solver_change"]
        data.update(settings, schema_version=2, selector=selector)
        return config_wire(data, self.root)

    def draft_part(self, request, txn):
        data = payload(request, ("edit_seq", "parts_ref", "index", "count", "chunk"))
        key, sim = self._simulation(request, txn.state)
        self._require_revision(request, sim, apply=True)
        seq = self._edit_seq(data, sim, apply=True)
        ref = ident(data["parts_ref"], "parts_ref")
        index, count = (number(data[name], name) for name in ("index", "count"))
        if not 0 <= index < count <= 64 or not isinstance(data["chunk"], str) or not data["chunk"]:
            invalid("chunk", "Invalid draft part metadata")
        groups = txn.state.setdefault("parts", {})
        now = time.time()
        for expired in [name for name, item in groups.items() if item["expires"] <= now]:
            del groups[expired]
        scope = [key, sim["revision"], seq, count]
        part = groups.setdefault(ref, {"scope": scope, "chunks": {}, "expires": now + 86400})
        if part["scope"] != scope:
            conflict("RevisionConflict", "parts_ref", None, ref, "draft")
        old = part["chunks"].get(str(index))
        if old is not None and old != data["chunk"]:
            conflict("IdempotencyConflict", "index", index, index, "draft")
        part["chunks"][str(index)] = data["chunk"]
        if sum(len(chunk.encode("utf-8")) for chunk in part["chunks"].values()) > 16 * MAX_BODY:
            raise WorkspaceError("PayloadTooLarge", phase="draft", field="chunk")
        return {"parts_ref": ref, "index": index, "received": len(part["chunks"]), "count": count}

    def draft_apply(self, request, txn):
        data = payload(request, ("edit_seq",), ("draft", "parts_ref"))
        if len(data) != 2:
            invalid("draft", "Supply exactly one inline draft or parts reference")
        key, sim = self._simulation(request, txn.state)
        self._require_revision(request, sim, apply=True)
        seq = self._edit_seq(data, sim, apply=True)
        parts = txn.state.get("parts", {})
        ref = data.get("parts_ref")
        if "parts_ref" in data:
            ident(ref, "parts_ref")
            part = parts.get(ref)
            if (not part or part["scope"][:3] != [key, sim["revision"], seq]
                    or part["expires"] <= time.time() or len(part["chunks"]) != part["scope"][3]):
                invalid("parts_ref", "Draft parts are incomplete, expired or belong to another edit")
            draft = decode("".join(part["chunks"][str(i)] for i in range(part["scope"][3])).encode("utf-8"))
        else:
            draft = data["draft"]
        planner = PlanService.restore(sim.get("planner", {}), simulation_id=sim["simulation_id"])
        if (isinstance(draft, dict) and isinstance(draft.get("settings"), dict)
                and {"grid_change", "solver_change"} & draft["settings"].keys() and seq == sim["edit_seq"]):
            conflict("PlanStale", "edit_seq", sim["edit_seq"] + 1, seq, "draft")
        config = self._config(self._draft_config(draft, sim, planner))
        planner.apply(config, edit_seq=seq, revision=sim["revision"])
        scope = self._scope(config)
        scope_version = digest([key, sim["revision"], seq, scope])
        draft_ref = digest([key, sim["revision"], seq, config.to_dict()])
        sim.update(edit_seq=seq, draft_revision=sim["revision"], planner=planner.persistent_state(), scope=scope,
                   scope_version=scope_version, draft_ref=draft_ref, latest_plan=None)
        txn.state.setdefault("simulations", {})[key] = sim
        txn.state["current_project"] = sim["project_id"]
        if ref:
            del parts[ref]
        return {"draft_ref": draft_ref, "edit_seq": seq, "expected_revision": sim["revision"],
                "logical_revision": sim["logical_revision"], "scope_version": scope_version,
                "backend": config.solver["backend"]}

    def draft_status(self, request, state):
        payload(request)
        _, sim = self._simulation(request, state)
        return {"edit_seq": sim["edit_seq"], "expected_revision": sim["revision"],
                "logical_revision": sim["logical_revision"], "draft_ref": sim.get("draft_ref")}

    @staticmethod
    def _grid_change(config, change):
        from .workload import grid_change

        try:
            return grid_change(config, change)
        except (ValueError, TypeError, OverflowError) as error:
            invalid("grid", str(error))

    def _grid_context(self, request, state, data):
        _, sim = self._simulation(request, state)
        self._require_revision(request, sim)
        self._edit_seq(data, sim)
        if data["draft_ref"] != sim.get("draft_ref"):
            conflict("PlanStale", "draft_ref", sim.get("draft_ref"), data["draft_ref"], "draft")
        planner = PlanService.restore(sim["planner"], simulation_id=sim["simulation_id"])
        return sim, planner._draft[0]

    def grid_settings(self, request, state):
        data = payload(request, ("edit_seq", "draft_ref"))
        _, config = self._grid_context(request, state, data)
        return public_data({"schema_version": 1, "draft_ref": data["draft_ref"], "edit_seq": data["edit_seq"],
                            "global_grid": config.grid, "mechanisms": [
                                {"id": item["id"], "grid": item.get("grid")} for item in config.mechanisms]})

    def grid_preview(self, request, state):
        from .workload import compare_grid_workload

        data = payload(request, ("edit_seq", "draft_ref", "change"), ("cursor", "limit"))
        sim, config = self._grid_context(request, state, data)
        proposed = self._grid_change(config, data["change"])
        # A speculative grid edit has no authority to discover commercial installations.
        if config.solver["backend"] != "cantera":
            raise WorkspaceError("NotAvailable", phase="plan", field="grid",
                                 reason="Grid workload preview is available for Cantera; check explicitly for other backends")
        if any(attempt["output"] == config.output and attempt["phase"] in _ACTIVE
               for attempt in state.get("attempts", {}).values()):
            raise WorkspaceError("WorkspaceActive", phase="plan", field="output", retryable=True)
        self._certify_compute()
        self._validate_input_references(config)
        try:
            comparison = compare_grid_workload(config, proposed, edit_seq=data["edit_seq"],
                                               expected_revision=sim["revision"], simulation_id=sim["simulation_id"])
        except (ValueError, OSError) as error:
            invalid("grid", public_data(str(error)))
        rows = comparison.pop("groups")
        version = digest([data["draft_ref"], data["change"], comparison, rows])
        return {**public_data(comparison), **page(rows, version, data, budget=MAX_BODY - 8192),
                "draft_ref": data["draft_ref"], "edit_seq": data["edit_seq"]}

    @staticmethod
    def _solver_change(config, change):
        from .backends.config import validate_backend_config

        if not isinstance(change, dict) or change.keys() != {"backend", "options"}:
            invalid("solver_change", "Expected a backend and portable options")
        backend, options = change["backend"], change["options"]
        allowed = {"version", "max_workers", "timeout_seconds"}
        if backend == "chemkin_cli":
            allowed |= {"retain_raw"}
        if not isinstance(options, dict) or options.keys() - allowed or (backend == "cantera" and options):
            invalid("solver_change", "Unexpected solver options")
        solver = deepcopy(config.solver)
        solver["backend"] = backend
        if backend in ("chemkin", "chemkin_cli"):
            solver[backend] = options
        try:
            return validate_backend_config(solver, config.dataset_configs)
        except (TypeError, ValueError, OverflowError) as error:
            invalid("solver_change", public_data(str(error)))

    @staticmethod
    def _require_solver_production(config):
        if config.solver["backend"] == "chemkin_cli":
            # T12a has no production-qualified cell or verified permit. T14 must
            # bind both to the actual build, input type and models in the plan.
            raise WorkspaceError("NotAvailable", phase="plan", field="solver.backend",
                                 reason="t14_qualification_missing · HOLD")

    def solver_settings(self, request, state):
        from .backends.chemkin_cli.capabilities import capability_matrix
        from .models import DEFAULT_SOLVER

        data = payload(request, ("edit_seq", "draft_ref"))
        _, config = self._grid_context(request, state, data)
        return {"edit_seq": data["edit_seq"], "draft_ref": data["draft_ref"],
                "backend": config.solver["backend"],
                "matrix": capability_matrix({}, "not_probed"),
                "numerics": {name: config.solver.get(name, DEFAULT_SOLVER[name]) for name in ("atol", "rtol")},
                **{backend: {key: value for key, value in config.solver.get(backend, {}).items()
                             if key in {"version", "max_workers", "timeout_seconds", "retain_raw"}}
                   for backend in ("chemkin", "chemkin_cli")}}

    @staticmethod
    def _solver_diagnosis(backend, version, location):
        from .backends.config import validate_backend_config

        options = {} if version is None else {"version": version}
        if not isinstance(backend, str) or backend not in ("cantera", "chemkin", "chemkin_cli"):
            invalid("backend", "Unknown solver backend")
        if backend != "chemkin_cli" and location is not None:
            invalid("installation", "This selection is reserved for the local command-line backend")
        solver = {"backend": backend}
        if backend != "cantera":
            solver[backend] = options
        try:
            validate_backend_config(solver)
        except (TypeError, ValueError) as error:
            invalid("version", str(error))

        if backend == "chemkin_cli":
            from .backends.chemkin_cli import doctor_chemkin_cli
            if location is not None:
                options["location"] = location
            return doctor_chemkin_cli(options)

        if backend == "cantera":
            return {"backend": backend, "code": "ok", "reason": "ansys_not_required",
                    "license_status": "not_applicable"}
        # Probe metadata and files only. Legacy doctor() imports the commercial
        # runtime in a child and can consume a permit.
        from importlib.metadata import PackageNotFoundError, version as package_version
        import os

        try:
            package = package_version("ansys-chemkin-core")
        except PackageNotFoundError:
            package = None
        wanted = version or os.environ.get("PYCK_CHEMKIN_VER")
        installed = []
        for key, value in os.environ.items():
            match = re.fullmatch(r"ANSYS([0-9]+)_DIR", key, flags=re.IGNORECASE)
            if match and value:
                version_code = match[1]
                home = Path(value)
                platform = "chemkin.win64" if os.name == "nt" else "chemkin.linuxx8664"
                ready = home.is_dir() and (home.parent / "reaction" / platform).is_dir()
                installed.append({"actual_version": version_code, "source": key, "files_present": ready})
        installed.sort(key=lambda row: int(row["actual_version"]), reverse=True)
        selected = next((item for item in installed if wanted in (None, item["actual_version"])), None)
        if package is None:
            code, reason = "package_missing", "ansys-chemkin-core"
        elif not re.match(r"^0\.2(?:\.|$)", package):
            code, reason = "package_version", "pychemkin_0_2_required"
        elif wanted and not selected and any(item["files_present"] for item in installed):
            code, reason = "version_mismatch", "requested_installation_missing"
        elif not selected or not selected["files_present"]:
            code, reason = "installation_missing", "ansys_runtime_missing"
        else:
            code, reason = "ok", "metadata_only"
        return {"backend": backend, "code": code, "reason": reason, "package_version": package,
                "requested_version": wanted, "actual_version": selected["actual_version"] if selected else None,
                "candidates": installed, "license_status": "unknown", "environment_initialized": False}

    def solver_doctor(self, request, state):
        data = payload(request, ("edit_seq", "draft_ref", "backend"), ("version", "installation"))
        self._grid_context(request, state, data)
        location = data.get("installation")
        if location is not None and (not isinstance(location, str) or not Path(location).is_absolute()):
            invalid("installation", "Expected a native local installation selection")
        return public_data(self._solver_diagnosis(data["backend"], data.get("version"), location))

    def solver_preview(self, request, state):
        from .backends.chemkin_cli import preview_chemkin_cli_inputs
        from .workspace_identity import _private_directory, scratch_directory

        data = payload(request, ("edit_seq", "draft_ref", "model", "version", "build_id",
                                 "parameters", "mechanism", "thermo"), ("installation", "transport"))
        _, config = self._grid_context(request, state, data)
        location = data.get("installation")
        if location is not None and (not isinstance(location, str) or not Path(location).is_absolute()):
            invalid("installation", "Expected a native local installation selection")
        report = self._solver_diagnosis("chemkin_cli", data["version"], location)
        model = data["model"]
        cells = report["capabilities"]
        if not isinstance(model, str) or model not in cells:
            return {"code": "unsupported_model", "reason": "unknown_model"}
        if report["code"] not in ("ok", "installation_missing") or not cells[model]["files_present"]:
            return {"code": report["code"], "reason": report["reason"]}
        if report["actual_version"] != data["version"] or report["build_id"] != data["build_id"]:
            return {"code": "version_mismatch", "reason": "installation_changed_since_detection"}

        paths = {}
        for field in ("mechanism", "thermo", "transport"):
            value = data.get(field)
            if value is None and field == "transport":
                continue
            if (not isinstance(value, str) or not Path(value).is_absolute()
                    or value.startswith(("\\\\", "//"))):
                invalid(field, "Expected a native local input selection")
            paths[field] = Path(value)
        # The adapter only reads the sources and generates fixed-name copies.
        # The entire preview workspace is discarded after returning the receipt.
        with scratch_directory(prefix="svp-", internal_path="svp-12345678/p/ckp-12345678/reactor.inp") as folder:
            private_copy_root = _private_directory(Path(folder) / "p")
            result = preview_chemkin_cli_inputs(
                model=model, version=report["actual_version"], parameters=data["parameters"],
                **paths, scratch_root=private_copy_root, protected_roots=(self.root, config.output))
        result.pop("preview_id", None)
        result.pop("cleanup_id", None)
        return public_data(result)

    def draft_selection_page(self, request, state):
        fields = ("edit_seq", "draft_ref", "scope_version", "project_revision")
        options = payload(request, optional=(*fields, "cursor", "mechanism_cursor", "limit"))
        if any(request.params[name] is not None for name in
               ("expected_revision", "plan_id", "config_digest", "run_id", "attempt_id")):
            invalid("params", "This read accepts only project and simulation identities")
        project = request.params["project_id"]
        simulation = ident(request.params["simulation_id"], "simulation_id")
        sim = state.get("simulations", {}).get(digest([project, simulation]), {})
        draft = sim.get("planner", {}).get("draft")
        binding = {
            "project_id": project, "simulation_id": simulation,
            "project_revision": sim["logical_revision"] if draft else self._project_revision(project),
            "edit_seq": sim["edit_seq"] if draft else -1,
            "draft_ref": sim["draft_ref"] if draft else None,
            "scope_version": sim["scope_version"] if draft else None,
        }
        for field in fields:
            if field not in options:
                continue
            expected = options[field]
            if field == "edit_seq":
                if type(expected) is not int or expected < -1:
                    invalid(field, "Expected a draft sequence or -1 for an unregistered draft")
            elif expected is not None:
                pattern = r"r[0-9]{6,}" if field == "project_revision" else r"[0-9a-f]{64}"
                if not isinstance(expected, str) or len(expected) > 128 or not re.fullmatch(pattern, expected):
                    invalid(field, "Expected a revision or digest from a selection page")
            if expected != binding[field]:
                raise WorkspaceError(
                    "SnapshotRequired", phase="draft", field=field, retryable=True,
                    differences=[{"field": field, "expected": expected, "actual": binding[field]}],
                )

        # The planner's registered config and scope are in the same journal snapshot.
        # A selector-free historical config carries no explicit selection.
        selector = draft[0].get("selector") if draft else None
        known = selector is not None
        rows = _selected_draft_rows(draft[0], selector, sim["scope"]) if known else []
        mechanisms = selector["mechanisms"] if known else []
        if public_data(mechanisms) != mechanisms:
            raise WorkspaceError("SelectorMismatch", phase="draft", field="mechanisms",
                                 reason="A selected mechanism has no public identifier")

        budget = MAX_BODY // 2 - 2048
        limit = options.get("limit", 256)
        result = {**binding, "selection_state": "known" if known else "unknown",
                  "selection_known": known, "limit": limit}
        for name, items, cursor_field, prefix in (
            ("rows", rows, "cursor", ""),
            ("mechanisms", mechanisms, "mechanism_cursor", "mechanism_"),
        ):
            cursor = options.get(cursor_field)
            stream = page(items, digest([binding, name]), {"limit": limit, "cursor": cursor}, budget=budget)
            next_cursor = stream["next_cursor"]
            result.update({
                name: stream["items"],
                f"{prefix}offset": int(cursor.rsplit(".", 1)[1]) if cursor else 0,
                f"{prefix}total": stream["total"],
                f"{prefix}has_more": next_cursor is not None,
                f"{prefix}next_cursor": next_cursor,
            })
        return result

    def _scope_projection(self, request, sim_key, version, parent, variant, build, *, draft_ref=None):
        key = ((version, parent), variant)
        with self.scope_cache_lock:
            cached = self.scope_cache.get(key)
            if cached is not None:
                self.scope_cache.move_to_end(key)
                return cached[2]
        result = freeze_json(build())
        size = len(encode(result))
        if size > _SCOPE_CACHE_BYTES:
            return result

        def remember(_, state):
            current = state.get("simulations", {}).get(sim_key, {})
            if current.get("scope_version") != version or (
                    draft_ref is not None and current.get("draft_ref") != draft_ref):
                return
            with self.scope_cache_lock:
                if self.ending or key in self.scope_cache:
                    return
                self.scope_cache[key] = sim_key, size, result
                self.scope_cache_bytes += size
                while (len(self.scope_cache) > _SCOPE_CACHE_ENTRIES
                       or self.scope_cache_bytes > _SCOPE_CACHE_BYTES):
                    _, (_, removed, _) = self.scope_cache.popitem(last=False)
                    self.scope_cache_bytes -= removed

        # Commit and cache admission share a lock so retired versions cannot be reinserted.
        self.service.journal.read(request, remember, locked=True)
        return result

    def scope_page(self, request, state):
        data = payload(request, optional=("scope_version", "parent_id", "cursor", "limit"))
        sim_key, sim = self._simulation(request, state)
        scope = sim.get("scope", {})
        parent = ident(data.get("parent_id") or "root", "parent_id")
        version = sim.get("scope_version")
        if data.get("scope_version") not in (None, version):
            raise WorkspaceError("SnapshotRequired", phase="scope", field="scope_version", retryable=True)
        if parent not in scope and parent != "root":
            invalid("parent_id", "Unknown scope node")
        result = self._scope_projection(
            request, sim_key, version, parent, encode([data.get("cursor"), data.get("limit", 256)]),
            # _scope stores public_data records in the journal at registration.
            partial(page, scope.get(parent, ()), digest([version, parent]), data, projected=True),
        )
        return {**result,
                "scope_version": version, "parent_id": parent}

    def scope_summary(self, request, state):
        fields = ("scope_version", "edit_seq", "draft_ref")
        data = payload(request, fields, ("cursor",))
        if any(request.params[name] is not None for name in
               ("expected_revision", "plan_id", "config_digest", "run_id", "attempt_id")):
            invalid("params", "This read accepts only project and simulation identities")
        sim_key, sim = self._simulation(request, state)
        binding = {name: sim.get(name) for name in fields}
        for field in fields:
            expected = data[field]
            if field == "edit_seq":
                if type(expected) is not int or expected < -1:
                    invalid(field, "Expected a draft sequence or -1 for an unregistered draft")
            elif expected is not None and (not isinstance(expected, str)
                                           or not re.fullmatch(r"[0-9a-f]{64}", expected)):
                invalid(field, "Expected a registered digest")
            if expected != binding[field]:
                raise WorkspaceError(
                    "SnapshotRequired", phase="scope", field=field, retryable=True,
                    differences=[{"field": field, "expected": expected, "actual": binding[field]}],
                )
        binding.update(project_id=sim["project_id"], simulation_id=sim["simulation_id"])
        summary = self._scope_projection(
            request, sim_key, binding["scope_version"], None, (binding["draft_ref"], binding["edit_seq"]),
            partial(_scope_counts, sim.get("scope", {}), sim.get("planner", {}).get("draft")),
            draft_ref=binding["draft_ref"],
        )
        nodes = summary["nodes"]
        # Reserve room for the binding, viewport selection, cursor and complete RPC envelope.
        result = page(nodes, digest(["summary", binding]), {"limit": len(nodes), "cursor": data.get("cursor")},
                      budget=MAX_BODY - 64 * 1024, projected=True, max_limit=len(nodes))
        return {**summary, **binding, "nodes": result["items"], "node_count": result["total"],
                "next_cursor": result["next_cursor"]}

    def _source(self, state, sim, source):
        if not isinstance(source, dict) or source.keys() != {"run_id", "attempt_id"}:
            invalid("source_ref", "Supply the source run and attempt")
        attempt_id = ident(source["attempt_id"], "attempt_id")
        prior = state.get("attempts", {}).get(attempt_id)
        if (not prior or any(prior[name] != source[name] for name in source)
                or any(prior[name] != sim[name] for name in ("simulation_id", "project_id"))
                or prior["phase"] in _ACTIVE):
            raise WorkspaceError("AttemptStale", phase="plan", field="source_ref")
        return prior

    def _validate_input_references(self, config):
        from .plan_inputs import FrozenFile, _yaml_references

        pending = [Path(m["path"]) for m in config.mechanisms if Path(m["path"]).suffix.lower() != ".inp"]
        seen = set()
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            for _, filename, _ in _yaml_references(FrozenFile.read(path)):
                candidate = (path.parent / filename).resolve(strict=True)
                if not candidate.is_relative_to(self.root) or candidate.is_relative_to(self.root / ".pyteck"):
                    raise WorkspaceError("Forbidden", phase="plan", field="mechanism_reference")
                pending.append(candidate)

    @staticmethod
    def _cache_policy(config, operation, prior):
        if not prior or operation not in {"resume", "retry_failed"}:
            return None
        from .plan_service import CacheRecord, _cache_reader
        from .recovery import reconcile_results

        directory = Path(prior["output"])
        marker = directory / "manifest.json"
        manifest = json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else {"cases": []}
        if marker.exists() and (manifest.get("run_id"), manifest.get("attempt_id")) != (
                prior["run_id"], prior["attempt_id"]):
            raise WorkspaceError("AttemptStale", phase="plan", field="source_ref")
        records = reconcile_results(directory, manifest)
        known = ({item["id"] for item in manifest["cases"]} if marker.exists()
                 else {item["case_id"] for item in prior["plan"]["tasks"]})
        read = _cache_reader(config)
        pending = {"cancelled", "skipped", "pending", "queued", "pending_at_snapshot"}
        failed = {"solver_failed", "no_ignition", "unverified", "failed", "timeout"}

        def lookup(task):
            record = records.get(task.case_id)
            status = record.get("status") if record else None
            if task.case_id not in known:
                raise WorkspaceError("PlanStale", phase="plan", field="source_ref",
                                     reason="Scope includes tasks outside the source attempt")
            if status == "indeterminate":
                return CacheRecord("F", "reconciliation", "Pending reconciliation", digest(record))
            hit = read(task)
            if hit and hit.action == "H":
                return hit
            retry = (status is None or status in pending) if operation == "resume" else status in failed
            if retry:
                return None
            if record:
                return CacheRecord("F", "source-attempt", "Retained source status", digest(record))
            return CacheRecord("F", "source-attempt", "Pending outside retry scope")
        return lookup

    def plan_check(self, request, txn):
        data = payload(request, ("edit_seq",), ("force", "operation", "source_ref"))
        key, sim = self._simulation(request, txn.state)
        self._require_revision(request, sim)
        self._edit_seq(data, sim)
        operation, force = data.get("operation", "start"), data.get("force", False)
        if not isinstance(operation, str) or operation not in _OPERATIONS or type(force) is not bool:
            invalid("operation", "Unknown operation or force flag")
        if force != (operation == "recompute"):
            invalid("force", "Only recompute accepts a force plan")
        source = data.get("source_ref")
        prior = self._source(txn.state, sim, source) if operation in {"resume", "retry_failed"} or source else None
        if source is not None and operation == "start":
            invalid("source_ref", "Start has no source attempt")
        planner = PlanService.restore(sim["planner"], simulation_id=sim["simulation_id"])
        config = planner._draft[0]
        self._require_solver_production(config)
        if prior and operation != "recompute" and Path(config.output) != Path(prior["output"]):
            invalid("source_ref", "Attempt refers to a different output")
        if any(rule["output"] == config.output and rule["phase"] in _ACTIVE
               for rule in txn.state.get("attempts", {}).values()):
            raise WorkspaceError("WorkspaceActive", phase="plan", field="output", retryable=True)
        self._certify_compute()
        planner._cache_lookup = self._cache_policy(config, operation, prior)
        self._validate_input_references(config)
        record = {"key": key, "operation": operation, "source_ref": source,
                  "logical_revision": sim["logical_revision"]}
        plan = planner.preview(force=force, binding=record)
        txn.state.setdefault("plan_index", {})[plan.plan_id] = record
        sim.update(planner=planner.persistent_state(), latest_plan=plan.plan_id)
        txn.state["simulations"][key] = sim
        head = plan.to_dict()
        return public_data({name: head[name] for name in
                            ("plan_id", "config_digest", "edit_seq", "expected_revision",
                             "simulation_id", "runtime_digest", "force", "totals")} | {
            "logical_revision": record["logical_revision"], "operation": operation,
            "task_count": len(plan.tasks), "group_count": len(head["groups"]),
            "warning_count": len(plan.warnings)})


    def _stored_plan(self, request, state):
        key, sim = self._simulation(request, state)
        self._require_revision(request, sim)
        plan_id = ident(request.params["plan_id"], "plan_id")
        record = state.get("plan_index", {}).get(plan_id)
        if not record or record["key"] != key:
            conflict("PlanStale", "plan_id", None, plan_id)
        if record["logical_revision"] != sim["logical_revision"]:
            conflict("RevisionConflict", "logical_revision", sim["logical_revision"], record["logical_revision"])
        stored = sim["planner"]["plans"][plan_id][0]
        if stored["config_digest"] != request.params["config_digest"]:
            conflict("PlanStale", "config_digest", stored["config_digest"], request.params["config_digest"])
        if stored["expected_revision"] != sim["revision"]:
            conflict("RevisionConflict", "expected_revision", sim["revision"], stored["expected_revision"])
        return key, sim, record, stored

    def _find_plan(self, request, state):
        key, sim, record, stored = self._stored_plan(request, state)
        planner = PlanService.restore(sim["planner"], simulation_id=sim["simulation_id"])
        plan, _, config = planner.plan(stored["plan_id"])
        return key, sim, record, planner, plan, config

    def plan_page(self, request, state):
        data = payload(request, optional=("view", "cursor", "limit", "previous_plan_id"))
        _, sim, _, stored = self._stored_plan(request, state)
        view = data.get("view", "tasks")
        previous = data.get("previous_plan_id")
        version = digest([stored["plan_id"], view, previous, sim["revision"]])
        if view == "tasks":
            from .plan_service import _load_task
            return page(stored["tasks"], version, data, project=lambda record: _load_task(record).to_dict())
        planner = PlanService.restore(sim["planner"], simulation_id=sim["simulation_id"])
        plan, _, _ = planner.plan(stored["plan_id"])
        if view == "groups":
            items = plan.to_dict()["groups"]
        elif view == "warnings":
            items = [{"message": item} for item in plan.warnings]
        elif view == "differences":
            other, _, _ = planner.plan(ident(previous, "previous_plan_id"))
            items = [{"kind": kind, "value": row} for kind, rows in plan.difference(other).items()
                     for row in rows]
        else:
            invalid("view", "Unknown plan page view")
        return page(items, version, data)

    def run(self, request, txn):
        data = payload(request, ("edit_seq",))
        key, sim, record, planner, plan, config = self._find_plan(request, txn.state)
        seq = self._edit_seq(data, sim)
        self._require_solver_production(config)
        operation = request.method.split(".")[1]
        if record["operation"] != operation:
            conflict("PlanStale", "operation", record["operation"], operation)
        source = record["source_ref"]
        prior = self._source(txn.state, sim, source) if source is not None else None
        echo_target = {name: request.params[name] for name in ("run_id", "attempt_id")}
        expected = source if operation in {"resume", "retry_failed"} else dict.fromkeys(echo_target)
        if echo_target != expected:
            raise WorkspaceError("AttemptStale", phase="dispatch", field="source_ref")
        self._certify_compute()
        output = Path(config.output)
        if operation == "recompute":
            output = output.with_name(output.name + "-recompute-" + uuid.uuid4().hex[:12])
        for attempt in txn.state.get("attempts", {}).values():
            used = Path(attempt["output"])
            if used == output:
                if attempt["phase"] in _ACTIVE:
                    raise WorkspaceError("WorkspaceActive", phase="dispatch", field="output", retryable=True)
                if (attempt["project_id"], attempt["simulation_id"]) != (sim["project_id"], sim["simulation_id"]):
                    raise WorkspaceError("Forbidden", phase="dispatch", field="output")
            elif used.is_relative_to(output) or output.is_relative_to(used):
                raise WorkspaceError("Forbidden", phase="dispatch", field="output")
        planner._cache_lookup = self._cache_policy(config, operation, prior)
        submission = planner.submit(SubmitRequest(plan.plan_id, plan.config_digest, sim["revision"],
                                                  seq, request.params["idempotency_key"]))
        from .plan_service import _store_plan

        attempt_id = uuid.uuid4().hex
        run_id = prior["run_id"] if operation in {"resume", "retry_failed"} else uuid.uuid4().hex
        accepted = {"project_id": sim["project_id"], "simulation_id": sim["simulation_id"],
                    "plan_id": plan.plan_id, "run_id": run_id, "attempt_id": attempt_id,
                    "receipt_ref": request.params["idempotency_key"], "phase": "accepted",
                    "operation": operation, "output": str(output), "config": config.to_dict(),
                    "plan": _store_plan(submission.plan), "totals": submission.plan.to_dict()["totals"],
                    "source_ref": source}
        txn.state.setdefault("attempts", {})[attempt_id] = accepted
        sim["planner"] = planner.persistent_state()
        txn.state["simulations"][key] = sim
        txn.emit("AttemptAccepted", phase="dispatch", **ids(accepted))
        return {**attempt_head(accepted), "cache_hits_added_count": len(submission.cache_hits_added),
                "output_ref": relative_ref(self.root, output)}

    def after_commit(self, request, receipt):
        if request.method == "draft.apply":
            sim_key = digest([request.params["project_id"], request.params["simulation_id"]])

            def retire(_, state):
                sim = state["simulations"][sim_key]
                with self.scope_cache_lock:
                    for key, (owner, size, _) in list(self.scope_cache.items()):
                        (version, parent), variant = key
                        if owner == sim_key and (version != sim["scope_version"] or (
                                parent is None and variant[0] != sim["draft_ref"])):
                            del self.scope_cache[key]
                            self.scope_cache_bytes -= size

            self.service.journal.read(request, retire, locked=True)
        if request.method.startswith("run."):
            ref = receipt["attempt_id"]
            stored = self.service.journal.read(request, lambda _, state: state["attempts"][ref])
            if stored["phase"] != "accepted":
                return
            with self.workers_lock:
                if ref in self.workers or self.ending:
                    return
                stop = Event()
                if stored.get("cancel_on_start"):
                    stop.set()
                thread = Thread(target=self._execute, args=(stored, stop), name=f"L2 attempt {ref[:8]}")
                self.workers[ref] = thread, stop
                thread.start()

    def _update_attempt(self, record, code, phase, **fields):
        def update(request, txn):
            txn.state["attempts"][record["attempt_id"]].update(phase=phase, **fields)
            txn.emit(code, phase=phase, log_ref=fields.get("log_ref"),
                     result_generation=fields.get("result_generation"),
                     reason=fields.get("reason"), **ids(record))
            return {"cancel_on_start": txn.state["attempts"][record["attempt_id"]].get("cancel_on_start", False)}
        return self._internal("service.attempt", update)[1]["result"]

    def _execute(self, record, stop):
        from .plan_service import _load_plan
        from .runner import run_project

        ref = record["attempt_id"]
        identity_fields = ids(record)
        phase = "dispatching"

        def event(code, identity, case_id, done, total, result=None):
            nonlocal phase
            if identity is None:
                phase = code.lower()
                self._update_attempt(record, code, phase)
                return
            if phase == "dispatching":
                phase = "running"
                self._update_attempt(record, "AttemptRunning", phase)
            details = {"case_id": case_id, "task_id": identity.task_id, "slot_id": identity.slot_id,
                       "slot_generation": identity.generation, "progress": {"done": done, "total": total}}
            if result is not None and result.reason:
                details.update(reason=public_data(result.reason)[:1000],
                               log_ref=f"attempt:{ref}:{identity.task_id}")
            self.service.journal.append_event(code, phase="running", **identity_fields, **details)

        try:
            transition = self._update_attempt(record, "AttemptDispatching", phase)
            if transition["cancel_on_start"]:
                stop.set()
            # Runtime preparation and result receipts can amend nested config/plan values.
            config = RunConfig.from_dict({**deepcopy(record["config"]), "output": record["output"]})
            with service_writer(self.root):
                manifest = run_project(config, cancel_event=stop, force_rerun=record["operation"] == "recompute",
                                       run_id=record["run_id"], attempt_id=ref,
                                       frozen_plan=_load_plan(deepcopy(record["plan"])), event=event)
            unknown = sum(item["status"] == "indeterminate" for item in manifest["results"])
            self._update_attempt(record, "AttemptFinished", manifest["status"],
                                 submitted=len(manifest["submitted_cases"]),
                                 committed=manifest.get("committed_dispatches"),
                                 indeterminate=unknown, result_generation=ref)
        except Exception as error:
            from .atomic_io import atomic_json

            log = self.work / "logs" / f"{ref}.json"
            try:
                log.parent.mkdir(parents=True, exist_ok=True)
                atomic_json(log, {"phase": phase, "type": type(error).__name__, "reason": str(error)})
            except OSError:
                pass
            self._update_attempt(record, "AttemptFailed", "failed", failed_phase=phase,
                                 reason=public_data(str(error))[:1000], log_ref=f"attempt:{ref}")
        finally:
            with self.workers_lock:
                self.workers.pop(ref, None)

    def _load_attempt(self, request, state):
        p = request.params
        record = state.get("attempts", {}).get(p["attempt_id"])
        if (not record or record["run_id"] != p["run_id"]
                or any(p[key] is not None and record[key] != p[key]
                       for key in ("project_id", "simulation_id", "plan_id"))):
            raise WorkspaceError("AttemptStale", phase="control")
        return record

    def attempt_status(self, request, state):
        payload(request)
        record = self._load_attempt(request, state)
        output = Path(record["output"])
        progress, tasks = None, []
        try:
            live = json.loads((output / "progress.json").read_text(encoding="utf-8"))
            if all(live.get(name) == record[name] for name in ("run_id", "attempt_id")):
                progress = {key: live.get(key) for key in
                            ("completed_cases", "total_cases", "pending_cases", "status_counts")}
                tasks = [{"case_id": item["id"], **{key: item.get(key) for key in
                          ("task_id", "slot_id", "generation")}} for item in live.get("active", [])[:64]]
        except (OSError, ValueError):
            pass
        return {**attempt_head(record), "output_ref": relative_ref(self.root, output),
                "failed_phase": record.get("failed_phase"), "progress": progress, "active_tasks": tasks}

    def receipt_get(self, request, state):
        data = payload(request, ("method", "receipt_ref"))
        return self.service.journal.receipt("local-user", ident(data["method"], "method"),
                                            ident(data["receipt_ref"], "receipt_ref"))

    def control(self, request, txn):
        from .run_ownership import cancel_run, request_skip_case

        record = self._load_attempt(request, txn.state)
        if record["phase"] not in _ACTIVE:
            raise WorkspaceError("AttemptStale", phase="control")
        identity = {name: record[name] for name in ("run_id", "attempt_id")}
        if request.method == "attempt.cancel":
            payload(request)
            if record["phase"] in {"accepted", "dispatching"}:
                record["cancel_on_start"] = True
                with self.workers_lock:
                    worker = self.workers.get(record["attempt_id"])
                    if worker:
                        worker[1].set()
                applied = True
            else:
                applied = cancel_run(record["output"], **identity)
        else:
            data = payload(request, ("case_id", "task_id"))
            applied = request_skip_case(record["output"], ident(data["case_id"], "case_id"),
                                        task_id=ident(data["task_id"], "task_id"), **identity)
        if not applied:
            raise WorkspaceError("AttemptStale", phase="control")
        txn.emit("CancelRequested" if request.method.endswith("cancel") else "SkipRequested",
                 phase="control", task_id=request.params["payload"].get("task_id"),
                 case_id=request.params["payload"].get("case_id"), **ids(record))
        return {**identity, **request.params["payload"], "accepted": True}

    def _require_idle(self, state):
        if any(record["phase"] in _ACTIVE for record in state.get("attempts", {}).values()):
            raise WorkspaceError("WorkspaceActive", phase="service", retryable=True)

    def cache_cleanup(self, request, txn):
        from .cache_maintenance import cleanup

        data = payload(request, ("categories", "confirmed"))
        if data["confirmed"] is not True or not isinstance(data["categories"], list):
            invalid("confirmed", "Cache cleanup requires confirmation and explicit categories")
        self._require_idle(txn.state)
        return public_data(cleanup(self.root, data["categories"]))

    def _session_selection(self, data):
        refs = data["sessions"]
        if not isinstance(refs, list) or not 1 <= len(refs) <= 64:
            invalid("sessions", "Select one to 64 sessions")
        return [str(self._resource(ref, "sessions", exists=True)) for ref in refs]

    def session_preview(self, request, state):
        from .session_maintenance import session_preview

        data = payload(request, ("sessions",))
        selected = self._session_selection(data)
        preview = session_preview(self.root, selected)
        return {"fingerprint": digest(preview["session_fingerprints"]),
                "blocked": public_data(preview["blocked"]), "sessions": data["sessions"]}

    def session_cleanup(self, request, txn):
        from .session_maintenance import delete_sessions, session_preview

        data = payload(request, ("sessions", "fingerprint", "confirmed"))
        if data["confirmed"] is not True:
            invalid("confirmed", "Session deletion requires explicit confirmation")
        self._require_idle(txn.state)
        selected = self._session_selection(data)
        preview = session_preview(self.root, selected)
        current = digest(preview["session_fingerprints"])
        if current != data["fingerprint"]:
            conflict("RevisionConflict", "fingerprint", current, data["fingerprint"], "cleanup")
        result = delete_sessions(self.root, selected, confirmed=True, preview=preview)
        return {"deleted": [relative_ref(self.root, path) for path in result["deleted"]],
                "skipped": public_data(result["skipped"]), "errors": public_data(result["errors"])}

    def stop_idle(self, request, txn):
        payload(request)
        self._require_idle(txn.state)
        txn.state["stopping"] = True
        return {"accepted": True}

    def close(self):
        with self.workers_lock:
            self.ending = True
            running = list(self.workers.values())
        with self.scope_cache_lock:
            self.scope_cache.clear()
            self.scope_cache_bytes = 0
        for _, stop in running:
            stop.set()
        for thread, _ in running:
            thread.join()


    def _project_write_revision(self, request):
        project = request.params["project_id"]
        actual = self._project_revision(project)
        expected = request.params["expected_revision"]
        if expected != actual or (project is not None and not isinstance(expected, str)):
            conflict("RevisionConflict", "expected_revision", actual, expected, "project")
        return project, expected

    def _project_published(self, txn, project):
        txn.state["current_project"] = project
        pointer = txn.project_publications.get(project)
        logical = pointer["revision"] if pointer else self._project_revision(project)
        saved = {item["simulation_id"]: item["revision"] for item in pointer["simulations"]} if pointer else {}
        count = 0
        for sim in txn.state.get("simulations", {}).values():
            if sim["project_id"] == project and sim["logical_revision"] != logical:
                sim.update(logical_revision=logical, revision=sim["revision"] + 1, latest_plan=None,
                           saved_simulation_revision=saved.get(sim["simulation_id"]))
                count += 1
        return logical, count

    def project_save(self, request, txn):
        from .project_repository import save_revision, revision_info, run_directories

        project, expected = self._project_write_revision(request)
        data = payload(request, ("draft_ref",), ("name", "attachment_additions", "confirmed_removed"))
        sim = next((sim for sim in txn.state.get("simulations", {}).values()
                    if sim["draft_ref"] == data["draft_ref"] and sim["project_id"] == project
                    and request.params["simulation_id"] in (None, sim["simulation_id"])), None)
        if sim is None:
            invalid("draft_ref", "Draft is unavailable for this project")
        if sim.get("draft_revision", sim["revision"]) != sim["revision"]:
            conflict("RevisionConflict", "draft_revision", sim["revision"], sim["draft_revision"], "project")
        additions = data.get("attachment_additions", [])
        removed = data.get("confirmed_removed", [])
        if not isinstance(additions, list) or not isinstance(removed, list):
            invalid("attachments", "Expected attachment lists")
        paths = {}
        for source in additions:
            saved = self._get_result(source, txn.state)
            paths[f"runs/{saved['result_id']}"] = saved["path"]
        revision = save_revision(self.root, data.get("name", ""), project=project,
                                 expected_revision=expected, config=sim["planner"]["draft"][0],
                                 attachment_additions=paths, confirmed_removed=removed, transaction=txn,
                                 **self._saved_simulation_config(sim, project))
        project = revision_info(revision)["project_id"]
        logical, invalidated = self._project_published(txn, project)
        attachments = {"count": len(run_directories(revision))}
        txn.state.setdefault("attachments", {})[project] = attachments
        txn.emit("ProjectSaved", phase="project", project_id=project)
        return {"project_id": project, "logical_revision": logical, "revision": revision.name,
                "attachments": attachments, "invalidated_count": invalidated}

    def project_rename(self, request, txn):
        from .project_repository import rename_project

        project, expected = self._project_write_revision(request)
        if project is None:
            invalid("project_id", "Rename requires an existing project")
        data = payload(request, ("name",))
        rename_project(self.root, project, data["name"], expected_revision=expected, transaction=txn)
        logical, invalidated = self._project_published(txn, project)
        return {"project_id": project, "logical_revision": logical, "invalidated_count": invalidated}


    def _saved_simulation_config(self, sim, project):
        if project is None:
            return {}
        from .project_repository import _project_dir, _read_metadata
        from .project_v3 import legacy_definition

        pointer = _read_metadata(_project_dir(self.root, project) / "project.json")
        known = next((item for item in pointer["simulations"] if item["simulation_id"] == sim["simulation_id"]), None)
        if known is None:
            # Existing T05 clients use a transport-local alias. Save it as a separate
            # definition rather than editing the last active saved simulation.
            known = next((item for item in pointer["simulations"] if item["name"] == sim["simulation_id"]), None)
        document = legacy_definition(sim["planner"]["draft"][0])
        document["name"] = known["name"] if known else sim["simulation_id"]
        # The repository updates the frozen draft after it has bundled inputs.
        document.pop("draft")
        document.pop("applied")
        if known:
            document["simulation_id"] = known["simulation_id"]
        return {"simulation": document, "simulation_revision": known["revision"] if known else None}

    def _project_view(self, request):
        from .project_repository import _project_dir, open_project

        return open_project(_project_dir(self.root, ident(request.params["project_id"], "project_id")))

    def project_open(self, request, state):
        data = payload(request, optional=("view", "cursor", "limit"))
        project = self._project_view(request)
        view = data.get("view", "simulations")
        if view not in {"simulations", "input_catalog", "attachments"}:
            invalid("view", "Unknown project view")
        head = {field: project[field] for field in ("project_id", "name", "revision", "schema_version",
                                                     "read_only", "active_simulation_id")}
        return {**head, **page(project[view], digest([head["project_id"], head["revision"], view]),
                               data, project=public_data)}

    def _attachment_delta(self, data, state):
        additions, removed = data.get("attachment_additions", []), data.get("confirmed_removed", [])
        if not isinstance(additions, list) or not isinstance(removed, list):
            invalid("attachments", "Expected attachment lists")
        paths = {}
        for reference in additions:
            item = self._get_result(reference, state)
            paths["runs/" + item["result_id"]] = item["path"]
        return paths, removed

    def project_update(self, request, txn):
        from .project_repository import revision_info, save_revision

        project, expected = self._project_write_revision(request)
        data = payload(request, optional=("name", "inputs", "attachment_additions", "confirmed_removed"))
        paths, removed = self._attachment_delta(data, txn.state)
        sources = {}
        for kind, refs in data.get("inputs", {}).items():
            if not isinstance(refs, list):
                invalid("inputs", "Each input kind requires a list")
            sources[kind] = [self._resource(ref, "inputs", exists=True) for ref in refs]
        revision = save_revision(self.root, data.get("name", ""), project=project, expected_revision=expected,
                                 inputs=sources, attachment_additions=paths, confirmed_removed=removed,
                                 transaction=txn)
        project = revision_info(revision)["project_id"]
        return self._v3_receipt(txn, project, "ProjectUpdated")

    def simulation_save(self, request, txn):
        from .project_repository import save_revision

        project, expected = self._project_write_revision(request)
        if not project:
            invalid("project_id", "Create a project before saving simulations")
        data = payload(request, ("simulation",), ("simulation_revision", "activate"))
        values = dict(data["simulation"])
        if values.keys() & {"simulation_id", "checked", "applied"}:
            invalid("simulation", "Checked and applied state is assigned by the service")
        if request.params["simulation_id"] is not None:
            values["simulation_id"] = ident(request.params["simulation_id"], "simulation_id")
        if type(data.get("activate", True)) is not bool:
            invalid("activate", "Expected a boolean")
        save_revision(self.root, project=project, expected_revision=expected, simulation=values,
                      simulation_revision=data.get("simulation_revision"), activate=data.get("activate", True),
                      transaction=txn)
        return self._v3_receipt(txn, project, "SimulationSaved")

    def _v3_receipt(self, txn, project, event):
        logical, invalidated = self._project_published(txn, project)
        pointer = txn.project_publications.get(project)
        if pointer is None:
            from .project_repository import _project_dir, _read_metadata
            pointer = _read_metadata(_project_dir(self.root, project) / "project.json")
        attachment_count = len(pointer["attachments"])
        txn.state.setdefault("attachments", {})[project] = {"count": attachment_count}
        txn.emit(event, phase="project", project_id=project, simulation_id=pointer["active_simulation_id"])
        return {"project_id": project, "revision": logical, "logical_revision": logical,
                "simulation_id": pointer["active_simulation_id"], "attachment_count": attachment_count,
                "invalidated_count": invalidated}

    def _project_simulation(self, request):
        project = self._project_view(request)
        sim = ident(request.params["simulation_id"], "simulation_id")
        item = next((row for row in project["simulations"] if row["simulation_id"] == sim), None)
        if item is None:
            invalid("simulation_id", "Simulation does not exist")
        return project, item

    def settings_export(self, request, state):
        from .yaml_io import dump_settings

        payload(request)
        _, sim = self._project_simulation(request)
        return {"yaml": dump_settings(self._settings(sim))}

    @staticmethod
    def _settings(sim):
        settings = sim["settings"]
        if not set(settings).intersection({"solver", "grid", "scope", "models", "model"}):
            settings = {"solver": settings}
        return {"grid": sim["grid_overrides"], **settings, "scope": sim["selection"].get("input_ids", [])}

    def settings_preview(self, request, state):
        from .yaml_io import preview_settings

        data = payload(request, ("yaml",))
        project, sim = self._project_simulation(request)
        try:
            return public_data(preview_settings(data["yaml"], self._settings(sim),
                                                bindings=[entry["input_id"] for entry in project["input_catalog"]]))
        except ValueError as error:
            invalid("yaml", str(error))

    def scratch_preflight(self, request, state):
        from .workspace_identity import scratch_preflight

        data = payload(request, optional=("internal_path", "required_bytes"))
        return scratch_preflight(**data)

    @staticmethod
    def _certify_compute():
        from .workspace_identity import scratch_preflight

        result = scratch_preflight()
        if not result["can_compute"]:
            raise WorkspaceError("NotAvailable", phase="scratch", **result)

    def archive_preview(self, request, state):
        from .project_archive import preview_project
        from .project_repository import _project_dir

        data = payload(request, optional=("mode", "selected"))
        project = ident(request.params["project_id"], "project_id")
        try:
            return preview_project(_project_dir(self.root, project), **data)
        except ValueError as error:
            invalid("archive", public_data(str(error)))

    def project_save_as(self, request, txn):
        from .project_archive import save_project_as
        from .project_repository import _project_dir

        project, expected = self._project_write_revision(request)
        data = payload(request, ("name",), ("mode", "selected"))
        if project is None:
            invalid("project_id", "Choose a source project")
        target = save_project_as(self.root, _project_dir(self.root, project), transaction=txn, **data)
        return self._v3_receipt(txn, target.name, "ProjectCopied")

    def _archive_path(self, value, *, exists=False):
        path = self._resource(value, "archive", exists=exists)
        parts = path.relative_to(self.root).parts
        if len(parts) < 2 or parts[0] != "exchange" or path.suffix != ".zip":
            invalid("archive", "Choose a ZIP file under the workspace exchange directory")
        return path

    def archive_import(self, request, txn):
        from .project_archive import import_project, import_simulation

        project, expected = self._project_write_revision(request)
        data = payload(request, ("archive",), ("name",))
        path = self._archive_path(data["archive"], exists=True)
        if project is None:
            target = import_project(self.root, path, data["name"], transaction=txn)
            project = target.name
        else:
            import_simulation(self.root, project, path, expected_revision=expected, transaction=txn)
        return self._v3_receipt(txn, project, "ArchiveImported")

    def archive_export(self, request, txn):
        from .project_archive import export_project, export_simulation
        from .project_repository import _project_dir

        project, expected = self._project_write_revision(request)
        data = payload(request, ("archive",), ("mode", "selected"))
        if project is None:
            invalid("project_id", "Choose a project")
        source = _project_dir(self.root, project)
        destination = self._archive_path(data.pop("archive"))
        simulation = request.params["simulation_id"]
        if simulation is None:
            export_project(source, destination, **data)
        else:
            export_simulation(source, ident(simulation, "simulation_id"), destination)
        return {"archive": relative_ref(self.root, destination), "revision": expected}

    def _record_result(self, txn, path, scope):
        manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        snapshot = manifest.get("snapshot", {})
        generation = snapshot.get("generation") or uuid.uuid4().hex
        result_id = uuid.uuid4().hex
        record = {"result_id": result_id, "generation": generation, "path": str(path),
                  "completeness": snapshot.get("completeness", "complete"),
                  "scope": scope, "case_count": len(manifest["cases"]),
                  "capabilities": {"can_view": True, "can_score": True, "can_plot": True,
                                   "can_analyze": False, "can_rerun": False}}
        txn.state.setdefault("results", {})[result_id] = record
        txn.emit("ResultRegistered", phase="result", result_generation=generation)
        return result_head(record)

    def resource_register(self, request, txn):
        selected = payload(request, ("relative", "purpose"))
        if selected["purpose"] != "result":
            invalid("purpose", "This registration accepts workspace result directories")
        source = self._resource(selected["relative"], "relative", exists=True)
        from .result_package import is_package
        from .project_archive import _check_ancestors, _regular
        lexical = self.root / selected["relative"]
        try:
            _check_ancestors(lexical.parent)
            _regular(lexical, directory=source.is_dir())
        except ValueError as error:
            invalid("relative", str(error))
        if not is_package(source) and not (source / "manifest.json").is_file():
            invalid("relative", "Choose a workspace result directory or .ptresult.zip")
        now = time.time()
        registrations = txn.state.setdefault("resources", {})
        for key in [key for key, entry in registrations.items() if entry["expires"] <= now]:
            del registrations[key]
        info = source.stat()
        key = uuid.uuid4().hex
        registrations[key] = {"relative": relative_ref(self.root, source),
                              "identity": [info.st_dev, info.st_ino], "expires": now + 3600}
        return {"resource_ref": key, "display_name": public_data(source.name)}

    def result_open(self, request, txn):
        from .project_archive import _check_ancestors, _regular
        from .live_snapshot import create_completed_snapshot
        from .result_access import portable_view
        from .result_package import import_result, is_package

        data = payload(request, ("resource_ref",))
        key = ident(data["resource_ref"], "resource_ref")
        registered = txn.state.get("resources", {}).get(key)
        if not registered or registered["expires"] <= time.time():
            raise WorkspaceError("Forbidden", phase="resource", field="resource_ref")
        source = self._resource(registered["relative"], "resource_ref", exists=True)
        lexical = self.root / registered["relative"]
        try:
            _check_ancestors(lexical.parent)
            info = _regular(lexical, directory=source.is_dir())
        except ValueError as error:
            raise WorkspaceError("Forbidden", phase="resource", field="resource_ref") from error
        if [info.st_dev, info.st_ino] != registered["identity"]:
            raise WorkspaceError("Forbidden", phase="resource", field="resource_ref")
        if is_package(source):
            imported = import_result(source, self.work / "packages")
            if imported["status"] == "quarantined":
                return imported
            path = imported.pop("directory")
            result_id, generation = imported["result_id"], imported["generation"]
            records = txn.state.setdefault("results", {})
            existing = records.get(result_id)
            if existing and existing["generation"] != generation:
                result_id = digest([result_id, generation])
            if result_id in records:
                return result_head(records[result_id])
            record = {**imported, "result_id": result_id, "scope": "package",
                      "path": path, "package_head": imported}
            for key in ("files", "histories", "origins"):
                record.pop(key)
            records[result_id] = record
            txn.emit("ResultRegistered", phase="result", result_generation=generation)
            return result_head(record)
        source = portable_view(source, workspace=self.work / "portable")
        path = create_completed_snapshot(source, workspace=self.root, destination_root=self.work / "views")
        return self._record_result(txn, path, "workspace_snapshot")

    def _get_result(self, data, state):
        if not isinstance(data, dict):
            invalid("result_id", "Expected a result reference")
        ref = ident(data.get("result_id"), "result_id")
        record = state.get("results", {}).get(ref)
        if not record or data.get("generation") != record["generation"]:
            conflict("RevisionConflict", "generation", record["generation"] if record else None,
                     data.get("generation"), "result")
        return record

    def _result_run(self, record):
        from .result_access import load_frozen_run, load_package_run

        head = record.get("package_head")
        if head is not None:
            return load_package_run(record["path"], head)
        return load_frozen_run(record["path"])

    def result_inspect(self, request, state):
        return result_head(self._get_result(payload(request, ("result_id", "generation")), state))

    def result_files(self, request, state):
        data = payload(request, ("result_id", "generation"), ("cursor", "limit"))
        record = self._get_result(data, state)
        head = record.get("package_head", {})
        items = [{"file": ref, **value} for ref, value in sorted(head.get("files", {}).items())]
        return page(items, digest([record["generation"], "files"]), data)

    def result_slice(self, request, state):
        from .plot_slices import result_slice

        data = payload(request, ("result_id", "generation"), (
            "series_ids", "window", "pixel_width", "plot_version", "offset", "full_rows"))
        record = self._get_result(data, state)
        if not record["capabilities"]["can_plot"]:
            raise WorkspaceError("NotAvailable", phase="result", field="series_ids",
                                 reason=record.get("capability_reasons", {}).get("can_plot"))
        options = {key: value for key, value in data.items() if key not in {"result_id", "generation"}}
        try:
            return result_slice(self._result_run(record), record["generation"], **options)
        except (ValueError, OSError, KeyError, TypeError) as error:
            invalid("slice", public_data(str(error)))

    def result_export(self, request, txn):
        from .result_package import ResultPackageError, export_result

        data = payload(request, ("result_id", "generation", "archive"), ("completeness", "charts_only"))
        record = self._get_result(data, txn.state)
        target = self._archive_path(data["archive"])
        if not target.name.lower().endswith(".ptresult.zip"):
            invalid("archive", "Use a .ptresult.zip file under workspace exchange")
        charts_only = data.get("charts_only", False)
        if type(charts_only) is not bool:
            invalid("charts_only", "Expected a boolean")
        try:
            result = export_result(record["path"], target,
                                   completeness=data.get("completeness", "complete"), charts_only=charts_only)
        except (ValueError, ResultPackageError) as error:
            invalid("archive", public_data(str(error)))
        return {"archive": relative_ref(self.root, target), "result": {
            key: result.get(key) for key in ("result_id", "generation", "completeness", "status", "capabilities")}}

    def result_attach(self, request, txn):
        from .project_repository import attach_result_package

        data = payload(request, ("result_id", "generation"))
        record = self._get_result(data, txn.state)
        project, expected = self._project_write_revision(request)
        if project is None or not record.get("package_head"):
            invalid("result", "Choose a project and a validated standalone result")
        if record["status"] != "ready":
            invalid("result", "A damaged result cannot be attached as a validated copy")
        attach_result_package(self.root, project, expected, record["path"], record["generation"], transaction=txn)
        return self._v3_receipt(txn, project, "ResultAttached")

    def result_new_draft(self, request, txn):
        from .project_repository import save_revision
        from .project_v3 import legacy_definition
        from .result_package import package_json

        data = payload(request, ("result_id", "generation", "name"))
        record = self._get_result(data, txn.state)
        project, expected = self._project_write_revision(request)
        if project is None or not record.get("package_head") or not record["capabilities"]["can_rerun"]:
            invalid("result", "A project and a result with complete portable inputs are required")
        from .project_repository import PORTABLE_PREFIX, _extended
        from .models import file_hash

        directory = Path(record["path"])
        self._result_run(record)
        plan = package_json(directory / "run/plan.json")
        config = {**plan["config"], "reuse_results": []}
        known = record["package_head"]["files"]
        inputs, required = {}, set()
        def reference(value, kind):
            if not isinstance(value, str) or not value.startswith("inputs/") or known.get(value, {}).get("status") != "verified":
                invalid("result", "A draft input is missing or damaged")
            checksum = known[value]["sha256"]
            source = _extended(directory / value)
            if file_hash(source) != checksum:
                invalid("result", "A frozen draft input changed")
            inputs.setdefault(kind, set()).add(source)
            required.add(checksum)
            return f"{PORTABLE_PREFIX}/objects/{checksum}{source.suffix.lower()}"
        config["datasets"] = [reference(config_ref, "xml") for config_ref in config["datasets"]]
        for mech in config["mechanisms"]:
            for key in ("path", "thermo", "transport"):
                if mech.get(key):
                    mech[key] = reference(mech[key], "mechanism" if key == "path" else key)
        for row in (config.get("selector") or {}).get("datasets", []):
            row["path"] = reference(row["path"], "xml")
        config["dataset_configs"] = {reference(ref, "xml"): settings for ref, settings in config.get("dataset_configs", {}).items()}
        definition = legacy_definition(config)
        definition.update(name=data["name"], applied=None, checked=None, required_inputs=sorted(required))
        save_revision(self.root, project=project, expected_revision=expected, simulation=definition,
                      inputs={key: sorted(paths) for key, paths in inputs.items()}, transaction=txn)
        return self._v3_receipt(txn, project, "ResultDraftCreated")

    def result_compare(self, request, state):
        data = payload(request, ("result_id", "generation", "other"), ("cursor", "limit"))
        left, right = self._get_result(data, state), self._get_result(data["other"], state)

        def cases(record):
            _, _, cases, results = self._result_run(record)
            by_case = {row.case_id: row for row in results}
            return {case.id: {"status": ("not_committed" if by_case[case.id].status == "pending_at_snapshot"
                                                    else by_case[case.id].status),
                               "predictions": by_case[case.id].predictions}
                    if case.id in by_case else {"status": "not_committed", "predictions": {}}
                    for case in cases}

        a, b = cases(left), cases(right)
        items = [{"case_id": key, "current": a.get(key, {}).get("status"),
                  "other": b.get(key, {}).get("status"), "current_values": a.get(key, {}).get("predictions"),
                  "other_values": b.get(key, {}).get("predictions")} for key in sorted(a.keys() | b.keys())]
        return page(items, digest([left["result_id"], left["generation"], right["result_id"],
                                   right["generation"], "compare"]), data)

    def result_derive(self, request, txn):
        from .result_access import derive_result

        data = payload(request, ("result_id", "generation"), ("options",))
        record = self._get_result(data, txn.state)
        destination = self.work / "derived" / uuid.uuid4().hex
        from .result_package import ResultPackageError
        try:
            derive_result(record["path"], destination, request.method.split(".")[1],
                          options=data.get("options"), head=record.get("package_head"))
        except ResultPackageError as error:
            raise WorkspaceError("NotAvailable", phase="result", field=error.capability,
                                 reason=error.head["capability_reasons"].get(error.capability)) from error
        except ValueError as error:
            invalid("options", public_data(str(error)))
        return {**self._record_result(txn, destination, "working_copy"),
                "output_ref": relative_ref(self.root, destination), "solves": 0}

    def result_combine(self, request, txn):
        from .saved_runs import combine_saved_runs

        data = payload(request, ("sources", "output"), ("dataset_policy",))
        if not isinstance(data["sources"], list) or len(data["sources"]) < 2:
            invalid("sources", "Choose two or more registered results")
        records = [self._get_result(source, txn.state) for source in data["sources"]]
        destination = self._output(data["output"])
        if destination.exists():
            invalid("output", "Choose an unused comparison output")
        from .result_access import require_capability, write_run_projection
        from .result_package import ResultPackageError
        from .atomic_io import atomic_json
        import shutil

        projections = self.work / "projections"
        sources = []
        try:
            for record in records:
                head = record.get("package_head")
                path = Path(record["path"])
                if head is not None:
                    require_capability(head, "can_score")
                    view = projections / head["generation"]
                    if not (view / "manifest.json").is_file():
                        try:
                            manifest, _, cases, results = write_run_projection(path, view, head)
                            committed = {result.case_id for result in results if result.status != "pending_at_snapshot"}
                            manifest["cases"] = [asdict(case) for case in cases if case.id in committed]
                            manifest["results"] = [asdict(result) for result in results if result.case_id in committed]
                            atomic_json(view / "manifest.json", manifest)
                        except BaseException:
                            shutil.rmtree(view, ignore_errors=True)
                            raise
                    path = view
                sources.append(path)
            combine_saved_runs(sources, destination, data.get("dataset_policy", "intersection"))
        except ResultPackageError as error:
            raise WorkspaceError("NotAvailable", phase="result", field=error.capability,
                                 reason=error.head["capability_reasons"].get(error.capability)) from error
        except ValueError as error:
            invalid("results", public_data(str(error)))
        return {**self._record_result(txn, destination, "comparison"),
                "output_ref": relative_ref(self.root, destination), "solves": 0}
