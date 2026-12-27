"""Seed an isolated workspace and update a saved simulation via the real CLI transport."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.error import URLError

from pyteck.respecth.workspace_client import WorkspaceClient, StaleDiscovery
from pyteck.respecth.workspace_entry import apply_config, write
from pyteck.respecth.workspace_protocol import WorkspaceError
from pyteck.respecth.workspace_identity import active_workspace_parent

REPO = Path(__file__).resolve().parents[3]

def authorized(stage):
    stage = stage.resolve(strict=True)
    if stage.parent != Path(r"E:\ptwork\runs").resolve() or not re.fullmatch(r"t085-[a-z0-9-]+", stage.name):
        raise SystemExit("Use a dedicated E:\\ptwork\\runs\\t085-* stage")
    if Path(os.environ["LOCALAPPDATA"]).resolve() != (stage / "local").resolve():
        raise SystemExit("LOCALAPPDATA must be the isolated test profile")
    return stage

def seed(stage):
    root = active_workspace_parent() / "g"
    root.mkdir()
    (root / "in").mkdir()
    source = REPO / "examples" / "respecth"
    xml, mechanism = (root / "in" / name for name in ("test.xml", "m.yaml"))
    shutil.copyfile(source / "synthetic-jsr.xml", xml)
    shutil.copyfile(source / "mechanisms" / "h2o2.yaml", mechanism)
    config = {
        "schema_version": 2, "datasets": [str(xml)],
        "mechanisms": [{"id": "m", "path": str(mechanism)}],
        "output": str(root / "results" / "run"), "workers": 2, "grid": {"enabled": False},
        "selector": {"datasets": [{"path": str(xml), "sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                                   "groups": {"dg1": [0]}}], "mechanisms": ["m"]},
    }
    with (stage / "evidence" / "restore-l2.log").open("xb") as log:
        process = subprocess.Popen([sys.executable, "-B", "-m", "pyteck.respecth.workspace_service", str(root)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
    client = WorkspaceClient(root, timeout=15)
    deadline = time.monotonic() + 25
    try:
        while True:
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"L2 startup failed, status={process.poll()}")
            try:
                client.snapshot()
                break
            except (FileNotFoundError, ConnectionRefusedError, StaleDiscovery, URLError):
                time.sleep(.1)
        initial = apply_config(client, config, simulation_id="seed")
        project = write(client, "project.save", payload={"draft_ref": initial["draft_ref"], "name": "T085 Cantera"})
        simulation, = client.open_project(project["project_id"])["items"]
        identity = {"project_id": project["project_id"], "simulation_id": simulation["simulation_id"]}
        draft = apply_config(client, config, **identity)
        other_config = {**config, "output": str(root / "results" / "run-alt")}
        apply_config(client, other_config, project_id=project["project_id"], simulation_id="alt")
        discovery, _ticket = client._credentials()
        receipt = {"workspace": str(root), "l2_pid": discovery["pid"], "l2_started": discovery["process_start"],
                   "launcher_pid": process.pid, **identity, "initial": draft}
        (stage / "restore.json").write_text(json.dumps(receipt), encoding="utf-8")
        return receipt
    except BaseException:
        process.terminate()
        process.wait(timeout=5)
        raise

def current(stage):
    data = json.loads((stage / "restore.json").read_text(encoding="utf-8"))
    workspace = data["workspace"]
    if Path(workspace) != active_workspace_parent() / "g":
        raise RuntimeError("Workspace escapes the fixture profile")
    return WorkspaceClient(workspace, timeout=30), {key: data[key] for key in ("project_id", "simulation_id")}

def change(stage, index):
    client, identity = current(stage)
    previous = client.call("draft.status", **identity)
    before = client.draft_selection_page(**identity)
    parent = "root"
    for _ in range(3):
        branch = client.call("scope.page", **identity, payload={"parent_id": parent})
        parent = branch["items"][0]["id"]
    leaves = client.call("scope.page", **identity, payload={"parent_id": parent})
    row = next(node["row"] for node in leaves["items"] if node["row"]["point_index"] == index)
    draft = write(client, "draft.apply", **identity, expected_revision=previous["expected_revision"], payload={
        "edit_seq": previous["edit_seq"] + 1,
        "draft": {"base_ref": previous["draft_ref"], "rows": [row], "mechanism_ids": ["m"], "settings": {}},
    })
    after = client.draft_selection_page(**identity)
    return {"client_pid": os.getpid(), "before": before, "apply": draft, "after": after,
            "last_event_seq": client.snapshot()["last_event_seq"]}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", type=Path)
    parser.add_argument("action", choices=("seed", "change", "stop"))
    parser.add_argument("--row", type=int)
    args = parser.parse_args()
    stage = authorized(args.stage)
    if args.action == "seed":
        result = seed(stage)
    elif args.action == "change":
        result = change(stage, args.row)
    else:
        client, _ = current(stage)
        result = write(client, "workspace.stop_idle")
    print(json.dumps(result, ensure_ascii=False))

if __name__ == "__main__":
    try:
        main()
    except WorkspaceError as failure:
        print(json.dumps(failure.details, ensure_ascii=False), file=sys.stderr)
        raise
