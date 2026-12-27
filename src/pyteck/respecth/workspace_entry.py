"""Shared L2 connection and submission helpers for CLI and transitional UI."""
from copy import deepcopy
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import URLError
import uuid

from .workspace_access import relative_ref
from .workspace_client import StaleDiscovery, WorkspaceClient
from .workspace_protocol import MAX_BODY, WorkspaceError, encode, public_data


def connect(root, *, start=False):
    client = WorkspaceClient(root, timeout=90)
    try:
        client.snapshot()
    except (FileNotFoundError, URLError, ConnectionRefusedError, StaleDiscovery):
        if not start:
            raise
    else:
        return client
    flags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
    child = subprocess.Popen(
        [sys.executable, "-B", "-m", "pyteck.respecth.workspace_service", str(client.identity.path)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=flags, start_new_session=os.name != "nt")
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        try:
            client.snapshot()
        except (FileNotFoundError, URLError, ConnectionRefusedError, StaleDiscovery):
            time.sleep(.10)
        else:
            return client
    raise ConnectionError(f"Controlled workspace service unavailable (launcher exit {child.poll()})")


def config_wire(config, root):
    data = deepcopy(config.to_dict() if hasattr(config, "to_dict") else config)
    for key in ("datasets", "reuse_results"):
        data[key] = [relative_ref(root, path) for path in data.get(key, [])]
    data["output"] = relative_ref(root, data["output"])
    data["dataset_configs"] = {relative_ref(root, path): settings
                               for path, settings in data.get("dataset_configs", {}).items()}
    for mechanism in data["mechanisms"]:
        for key in ("path", "thermo", "transport"):
            if mechanism.get(key):
                mechanism[key] = relative_ref(root, mechanism[key])
    if data.get("selector"):
        for entry in data["selector"]["datasets"]:
            entry["path"] = relative_ref(root, entry["path"])
    data.get("solver", {}).pop("_backend_runtime", None)
    return {"config": data}


def write(client, method, *, key=None, **params):
    return client.call(method, idempotency_key=key or uuid.uuid4().hex, **params)


def apply_config(client, config, *, simulation_id, project_id=None, edit_seq=None, revision=None):
    if edit_seq is None or revision is None:
        previous = client.call("draft.status", simulation_id=simulation_id, project_id=project_id)
        if edit_seq is None:
            edit_seq = previous["edit_seq"] + 1
        if revision is None:
            revision = previous["expected_revision"]
    ids = {"project_id": project_id, "simulation_id": simulation_id, "expected_revision": revision}
    draft = config_wire(config, client.identity.path)
    serialized = encode(draft)
    if len(serialized) < MAX_BODY - 4096:
        data = {"edit_seq": edit_seq, "draft": draft}
    else:
        step = 256 * 1024
        chunks = [serialized[i:i + step].decode("ascii") for i in range(0, len(serialized), step)]
        parts_ref = uuid.uuid4().hex
        for i, chunk in enumerate(chunks):
            write(client, "draft.part", **ids,
                  payload={"edit_seq": edit_seq, "parts_ref": parts_ref,
                           "index": i, "count": len(chunks), "chunk": chunk})
        data = {"edit_seq": edit_seq, "parts_ref": parts_ref}
    return write(client, "draft.apply", **ids, payload=data)


def check_config(client, config, *, simulation_id, operation="start", source_ref=None, project_id=None):
    draft = apply_config(client, config, simulation_id=simulation_id, project_id=project_id)
    head = write(client, "plan.check", simulation_id=simulation_id, project_id=project_id,
                 expected_revision=draft["expected_revision"],
                 payload={"edit_seq": draft["edit_seq"], "operation": operation,
                          "force": operation == "recompute", "source_ref": source_ref})
    return {**head, "project_id": project_id, "draft_ref": draft["draft_ref"]}


def submit(client, plan, *, source_ref=None, key=None):
    fields = ("project_id", "simulation_id", "expected_revision", "plan_id", "config_digest")
    return write(client, f"run.{plan['operation']}", key=key, **{name: plan[name] for name in fields},
                 **(source_ref or {}), payload={"edit_seq": plan["edit_seq"]})


def result_ref(entry):
    return {name: entry[name] for name in ("result_id", "generation")}


def open_result(client, path):
    relative = relative_ref(client.identity.path, path)
    selected = write(client, "resource.register", payload={"relative": relative, "purpose": "result"})
    return write(client, "result.open", payload={"resource_ref": selected["resource_ref"]})


def wait_attempt(client, receipt):
    identity = {name: receipt[name] for name in ("run_id", "attempt_id")}
    while True:
        latest = client.call("attempt.status", **identity)
        if latest["phase"] not in {"accepted", "dispatching", "running", "scoring", "plotting"}:
            return latest
        time.sleep(.4)


def show_error(error):
    if isinstance(error, WorkspaceError):
        return {"status": error.status, "error": error.details}
    return {"error": public_data(str(error))}
