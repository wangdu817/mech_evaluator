"""Prepare a real Cantera result package for the desktop review and visual checks."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET

from restore import authorized, current, REPO
from pyteck.respecth.workspace_entry import apply_config, open_result, result_ref, submit, write

def identity(plan, project, simulation):
    return {**plan, "project_id": project, "simulation_id": simulation, "operation": "start"}

def build_inputs(root):
    fixture = REPO / "examples" / "respecth"
    base = root / "v"
    base.mkdir()
    mechanisms = []
    text = (fixture / "mechanisms" / "h2o2.yaml").read_text(encoding="utf-8")
    for index, scale in enumerate((1.0, 1.20, .85), 1):
        identifier = f"M{index:02d}"
        target = base / f"{identifier}.yaml"
        output = re.sub(r"(rate-constant:\s*\{A:\s*)([0-9.eE+-]+)", lambda m: m[1] + f"{float(m[2])*scale:.9g}", text, count=9)
        target.write_text(f"# T08.5 synthetic validation, fixture kinetic multiplier {scale}\n" + output, encoding="utf-8")
        mechanisms.append({"id": identifier, "path": str(target)})
    datasets = []
    for pressure in (1, 10, 20):
        source = ET.parse(fixture / "synthetic-jsr.xml")
        source.find("./commonProperties/property[@name='pressure']/value").text = str(pressure)
        group = source.find("./dataGroup")
        group.set("id", f"p{pressure}")
        group.set("label", f"{pressure} atm")
        for point in group.findall("dataPoint"):
            group.remove(point)
        for index, temperature in enumerate(range(730, 1161, 60)):
            item = ET.SubElement(group, "dataPoint")
            ET.SubElement(item, "T_column").text = str(temperature)
            ET.SubElement(item, "obs0").text = f"{.108 - index*.011 - pressure*.0009:.6f}"
            ET.SubElement(item, "obs1").text = f"{.004 + index*.012 + pressure*.0008:.6f}"
        target = base / f"p{pressure}.xml"
        source.write(target, encoding="utf-8", xml_declaration=True)
        datasets.append(target)
    return datasets, mechanisms

def configured(root, datasets, mechanisms, output="visual", count=None):
    groups = {}
    for path in datasets:
        group, = ET.parse(path).findall("./dataGroup")
        rows = group.findall("dataPoint")
        groups[path] = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        "groups": {group.get("id"): list(range(len(rows) if count is None else count))}}
    return {"schema_version": 2, "datasets": [str(path) for path in datasets], "mechanisms": mechanisms,
            "selector": {"datasets": list(groups.values()), "mechanisms": [item["id"] for item in mechanisms]},
            "output": str(root / "r" / output), "grid": {"enabled": False}, "workers": 2}

def check(client, config, project_id, simulation_id):
    ids = {"project_id": project_id, "simulation_id": simulation_id}
    applied = apply_config(client, config, **ids)
    checked = write(client, "plan.check", **ids, expected_revision=applied["expected_revision"],
                    payload={"edit_seq": applied["edit_seq"], "operation": "start", "force": False, "source_ref": None})
    return identity(checked, project_id, simulation_id)

def wait(client, run):
    target = {key: run[key] for key in ("run_id", "attempt_id")}
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        state = client.call("attempt.status", **target)
        if state["phase"] not in {"accepted", "dispatching", "running", "scoring", "plotting"}:
            if state["phase"] != "completed":
                raise RuntimeError(json.dumps(state, ensure_ascii=False))
            return state
        time.sleep(.5)
    raise TimeoutError("Real Cantera run did not complete")

def prepare(stage):
    client, sim = current(stage)
    root = client.identity.path
    datasets, mechanisms = build_inputs(root)
    config = configured(root, datasets, mechanisms)
    plan = check(client, config, sim["project_id"], "plot-seed")
    run = submit(client, plan)
    completed = wait(client, run)
    opened = open_result(client, root / run["output_ref"])
    (root / "exchange").mkdir(exist_ok=True)
    archive_path = "exchange/standalone.ptresult.zip"
    package = write(client, "result.export", payload={**result_ref(opened), "archive": archive_path})
    external = open_result(client, root / archive_path)
    catalog = client.result_slice(**result_ref(external))
    small_b = configured(root, datasets[:1], mechanisms[:2], output="b", count=3)
    applied = apply_config(client, small_b, **sim)
    data = {"plan": plan, "accepted": run, "completed": completed, "package": package, "result": external,
            "catalog": catalog, "b_draft": applied, "archive": archive_path}
    (stage / "evidence" / "visual-result.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"result":result_ref(external), "attempt":run["attempt_id"], "tasks":completed["committed"]}

def run_background(stage):
    client, sim = current(stage)
    root = client.identity.path
    datasets = [root / "v" / f"p{p}.xml" for p in (1,10,20)]
    mechanisms = [{"id": f"M{i:02d}", "path": str(root / "v" / f"M{i:02d}.yaml")} for i in range(1,4)]
    plan = check(client, configured(root, datasets, mechanisms, output="background"), sim["project_id"], "background")
    attempt = submit(client, plan)
    (stage / "evidence" / "visual-background.json").write_text(json.dumps({"plan":plan,"attempt":attempt}), encoding="utf-8")
    return attempt

if __name__ == "__main__":
    stage = authorized(Path(sys.argv[1]))
    print(json.dumps((prepare if sys.argv[2] == "prepare" else run_background)(stage), ensure_ascii=False))
