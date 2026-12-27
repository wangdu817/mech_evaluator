"""Sample a released desktop and its private real two-slot Cantera workload."""
import csv
import hashlib
import json
import os
import re
from pathlib import Path
import psutil
import subprocess
import sys
import time

from restore import authorized, current
from pyteck.respecth.workspace_entry import apply_config, write, submit

if __name__=="__main__":
    stage=authorized(Path(sys.argv[1]))
    exe=Path(sys.argv[2]).resolve(strict=True)
    if not exe.is_relative_to(stage) or exe.parent.name!="release":
        raise ValueError("Select the private Release executable")
    client, owner=current(stage)
    workspace=client.identity.path
    snapshot=client.snapshot()
    if snapshot["state"]["active_attempt_count"]:
        raise RuntimeError("The isolated workspace already has an active attempt")
    from importlib.util import spec_from_file_location, module_from_spec
    visual_spec=spec_from_file_location("visual_fixture",Path(__file__).with_name("visual-fixture.py"))
    visual=module_from_spec(visual_spec)
    visual_spec.loader.exec_module(visual)
    datasets=[workspace/"v"/f"p{p}.xml" for p in (1,10,20)]
    mechanisms=[{"id":f"M{i:02d}","path":str(workspace/"v"/f"M{i:02d}.yaml")} for i in range(1,4)]
    workload=os.environ.get("RESPECTH_GATE_MEMORY_WORKLOAD","memory-dual")
    if not re.fullmatch(r"memory-dual(?:-[a-z0-9-]+)?",workload):
        raise ValueError("Invalid test workload identity")
    cfg=visual.configured(workspace,datasets,mechanisms,output=workload)
    ids={"project_id":owner["project_id"],"simulation_id":workload}
    applied=apply_config(client,cfg,**ids)
    answer=write(client,"plan.check",**ids,expected_revision=applied["expected_revision"],
                 payload={"edit_seq":applied["edit_seq"],"operation":"start","force":False,"source_ref":None})
    plan=visual.identity(answer,ids["project_id"],ids["simulation_id"])
    if plan["totals"]["Q"]<48:
        raise RuntimeError("Not enough real queued work for the slot phase")
    env={"RESPECTH_GATE_WORKSPACE":str(workspace),"RESPECTH_GATE_WEBVIEW":str(stage/"webview-memory")}
    desktop=subprocess.Popen([str(exe)],cwd=stage,env=os.environ|env,creationflags=subprocess.CREATE_NO_WINDOW)
    def file_rows():
        with (stage/"evidence"/"memory.csv").open(encoding="utf-8",newline="") as stream:
            return list(csv.DictReader(stream))
    sampler=None
    try:
        deadline=time.monotonic()+20
        while time.monotonic()<deadline and not any(
            child.name().lower()=="msedgewebview2.exe" for child in psutil.Process(desktop.pid).children(recursive=True)):
            time.sleep(.05)
        if desktop.poll() is not None or time.monotonic()>=deadline:
            raise RuntimeError("The release host and its WebView2 did not start")
        time.sleep(1.5)
        sampler_start=time.perf_counter_ns()
        with (stage/"evidence"/"memory-solve-sampler.log").open("xb") as log:
            sampler=subprocess.Popen([sys.executable,"-B",str(Path(__file__).with_name("memory.py")),str(stage),
                "--host-pid",str(desktop.pid),"--phase","two_slots","--layer","win11-100","--duration","75"],
                cwd=stage,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
            until=time.monotonic()+6
            while True:
                try:
                    rows=[row for row in file_rows() if row["phase"]=="two_slots" and int(row["session"])>=sampler_start]
                except FileNotFoundError:
                    rows=[]
                if rows and rows[-1]["complete"]=="True":
                    session=rows[-1]["session"]
                    break
                if sampler.poll() is not None or time.monotonic()>until:
                    raise RuntimeError("No simultaneous pre-action sample")
                time.sleep(.07)
            before=time.perf_counter_ns()
            attempt=submit(client,plan)
            terminal=visual.wait(client,attempt)
            after=time.perf_counter_ns()
            if sampler.wait(timeout=100)!=0:
                raise RuntimeError("Sampling process failed")
        with exe.open("rb") as stream:
            exe_sha256=hashlib.file_digest(stream,"sha256").hexdigest()
        data={"phase":"two_slots","session":session,"action_start_ns":before,"action_end_ns":after,
              "attempt_ids":[attempt["attempt_id"]],"accepted":attempt,"terminal":terminal,"plan":plan,
              "host_pid":desktop.pid,"exe_sha256":exe_sha256,
              "freeze_file":os.environ.get("RESPECTH_GATE_MEMORY_FREEZE"),
              "driver_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
        # This run owns the dedicated window manifest.
        with (stage/"evidence"/"memory-windows-r3.json").open("x",encoding="utf-8") as stream:
            json.dump([data],stream,indent=2)
    finally:
        if sampler and sampler.poll() is None:
            sampler.terminate()
            sampler.wait(timeout=5)
        if desktop.poll() is None:
            desktop.terminate()
            desktop.wait(timeout=5)
