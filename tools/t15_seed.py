"""Submit a small real Cantera replay from the packaged example inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

from pyteck.respecth.backends.chemkin_cli.capabilities import capability_matrix
from pyteck.respecth.reader import load_experiment
from pyteck.respecth.scope_selector import row_ref, selector_from_rows
from pyteck.respecth.workspace_entry import check_config, connect, submit, wait_attempt, write
from pyteck.respecth.workspace_identity import active_workspace_parent, scratch_preflight

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("stage", type=Path)
args = parser.parse_args()
stage = args.stage.resolve()
core = stage / "Workbench App" / "managed/core/0.1.0"
assert Path(sys.executable).is_relative_to(core)
root = active_workspace_parent() / "回归 工作区"
root.mkdir(exist_ok=True)
inputs = root / "输入 示例"
inputs.mkdir(exist_ok=True)
examples = core / "examples/respecth"
xml = inputs / "synthetic-ignition.xml"
mech = inputs / "h2o2.yaml"
shutil.copyfile(examples / xml.name, xml)
shutil.copyfile(examples / "mechanisms" / mech.name, mech)
experiment = load_experiment(xml)
rows = [row_ref(experiment, group.id, i)
        for group in experiment.groups for i in range(len(group.conditions))]
client = connect(root, start=True)
project = write(client, "project.update", payload={"name": "T15 发布包回归 " + uuid4().hex[:6]})
project_id = project["project_id"]
simulation = write(
    client, "simulation.save", project_id=project_id, expected_revision=project["logical_revision"],
    payload={"simulation": {"name": "Cantera 点火延迟"}},
)
config = {
    "schema_version": 2, "datasets": [str(xml)],
    "mechanisms": [{"id": "h2o2", "path": str(mech)}],
    "selector": selector_from_rows([experiment], rows, ["h2o2"]),
    "output": str(root / "runs" / ("t15-" + simulation["simulation_id"][:12])), "workers": 1,
    "solver": {"backend": "cantera"}, "grid": {"enabled": False},
}
plan = check_config(client, config, simulation_id=simulation["simulation_id"], project_id=project_id)
receipt = submit(client, plan)
active = client.call("attempt.status", run_id=receipt["run_id"], attempt_id=receipt["attempt_id"])
busy = subprocess.run(
    ["powershell.exe", "-NoProfile", "-File", str(core.parents[2] / "manage.ps1"),
     "-Action", "Activate", "-Component", "shell"],
    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
    creationflags=subprocess.CREATE_NO_WINDOW,
)
terminal = wait_attempt(client, receipt)
assert terminal["phase"] == "completed", terminal
long_path = stage / ("a" * 80)
guard = scratch_preflight(long_path)
assert guard["reason"]["code"] == "RootTooLong", guard
evidence = {
    "source": str(sys.executable), "project_id": project_id, "simulation_id": simulation["simulation_id"],
    "active_before_switch": active["phase"],
    "switch_exit": busy.returncode, "switch_busy_error": "process is active" in busy.stderr,
    "t14_v252": capability_matrix({}),
    "requested_rows": len(rows), "plan": plan, "terminal": terminal, "scratch_guard": guard,
    "input_sha256": {item.name: hashlib.sha256(item.read_bytes()).hexdigest() for item in (xml, mech)},
}
(stage / "evidence" / "seed.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
