"""Force-kill only the authenticated L2 fixture process during a real dual-slot run."""
import json
from pathlib import Path
import subprocess
import sys
import time
import psutil

from restore import authorized,current,WorkspaceClient,StaleDiscovery,URLError
from pyteck.respecth.workspace_entry import apply_config,submit,write
from pyteck.respecth.workspace_protocol import WorkspaceError

def events(root):
    path=root/".pyteck"/"state"/"l2"/"events.jsonl"
    lines=path.read_bytes().splitlines()
    result=[]
    for line in lines:
        try:
            result.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return result

def reopen(root,log,old):
    child=subprocess.Popen([sys.executable,"-B","-m","pyteck.respecth.workspace_service",str(root)],
          stdin=subprocess.DEVNULL,stdout=log,stderr=log,
          creationflags=subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP)
    deadline=time.monotonic()+30
    client=WorkspaceClient(root,timeout=5)
    while time.monotonic()<deadline:
        if child.poll() is not None:
            break
        try:
            state=client.snapshot()
            identity,_=client._credentials()
        except (FileNotFoundError,PermissionError,ConnectionRefusedError,StaleDiscovery,URLError):
            time.sleep(.1)
        else:
            if identity["instance_id"]!=old:
                return child,client,state,identity
    if child.poll() is None:
        child.terminate()
        child.wait(timeout=5)
    raise RuntimeError("Replacement fixture L2 failed to authenticate")

def run(stage):
    client,owner=current(stage)
    root=client.identity.path
    reference=client.snapshot()
    service,old_token=client._credentials()
    suffix=str(time.time_ns())[-10:]
    real=psutil.Process(service["pid"])
    if (real.create_time()!=service["process_start"] or str(root) not in real.cmdline()
            or "pyteck.respecth.workspace_service" not in real.cmdline()):
        raise RuntimeError("Discovery process is not the owned test service")
    marks=(1,10,20)
    files=[root/"v"/f"p{n}.xml" for n in marks]
    import hashlib
    config={"schema_version":2,"datasets":list(map(str,files)),
            "mechanisms":[{"id":f"M{i:02d}","path":str(root/"v"/f"M{i:02d}.yaml")} for i in (1,2,3)],
            "selector":{"datasets":[{"path":str(path),"sha256":hashlib.sha256(path.read_bytes()).hexdigest(),
                                  "groups":{f"p{n}":list(range(8))}} for n,path in zip(marks,files)],
                        "mechanisms":["M01","M02","M03"]},
            "output":str(root/"r"/("l2-kill-"+suffix)),"workers":2,"grid":{"enabled":False}}
    target={"project_id":owner["project_id"],"simulation_id":"restart-l2"}
    applied=apply_config(client,config,**target)
    head=write(client,"plan.check",**target,expected_revision=applied["expected_revision"],
               payload={"edit_seq":applied["edit_seq"],"operation":"start","force":False,"source_ref":None})
    head.update(**target,operation="start")
    key="t085-force-kill-l2-"+suffix
    accepted=submit(client,head,key=key)
    ids={k:accepted[k] for k in ("run_id","attempt_id")}
    deadline=time.monotonic()+30
    while time.monotonic()<deadline:
        status=client.call("attempt.status",**ids)
        notes=[e for e in events(root) if e.get("attempt_id")==accepted["attempt_id"]]
        slots={e["slot_id"] for e in notes if e["code"]=="TaskDispatched"}
        members=real.children(recursive=True)
        if status["phase"]=="running" and len(slots)==2 and len(members)>=2:
            break
        if status["phase"] not in {"accepted","dispatching","running"}:
            raise RuntimeError(f"Test attempt reached {status['phase']} before the injection")
        time.sleep(.08)
    else:
        raise RuntimeError("Could not observe an active worker on both slots")
    members_before=[{"pid":p.pid,"birth":p.create_time(),"name":p.name()} for p in members]
    trigger=time.monotonic_ns()
    kill=subprocess.run(["taskkill.exe","/F","/PID",str(real.pid)],capture_output=True,
                        creationflags=subprocess.CREATE_NO_WINDOW,timeout=6)
    if kill.returncode:
        raise RuntimeError(f"Could not kill fixture service, status {kill.returncode}")
    clear_at={}
    while time.monotonic_ns()-trigger<10_000_000_000:
        for child in members_before:
            key_name=str(child["pid"])
            if key_name in clear_at:
                continue
            try:
                remaining=psutil.Process(child["pid"])
                alive=remaining.is_running() and remaining.create_time()==child["birth"]
            except psutil.NoSuchProcess:
                alive=False
            if not alive:
                clear_at[key_name]=(time.monotonic_ns()-trigger)/1e6
        if len(clear_at)==len(members_before):
            break
        time.sleep(.04)
    with (stage/"evidence"/"l2-owned-exit.json").open("x",encoding="utf-8") as detail:
        json.dump({"attempt":accepted["attempt_id"],"pid":service["pid"],"birth":service["process_start"],
                   "members":members_before,"clear_ms":clear_at},detail,indent=2)
    with (stage/"evidence"/"l2-restart-r2.log").open("xb") as log:
        launcher,restored,snapshot,identity=reopen(root,log,service["instance_id"])
    try:
        with restored._open("/v1/events",identity,old_token,last_id=snapshot["last_event_seq"]):
            old_token_status=200
    except WorkspaceError as failure:
        old_token_status=failure.status
    current_status=restored.call("attempt.status",**ids)
    repeated=submit(restored,head,key=key)
    all_events=events(root)
    recovery_events=[e for e in all_events if e.get("attempt_id")==ids["attempt_id"]]
    fixture=stage/"restore.json"
    bound=json.loads(fixture.read_text(encoding="utf-8"))
    bound.update(l2_pid=identity["pid"],l2_started=identity["process_start"],launcher_pid=launcher.pid)
    fixture.write_text(json.dumps(bound),encoding="utf-8")
    evidence={"old_instance":service["instance_id"],"new_instance":identity["instance_id"],
         "old_pid":service["pid"],"new_pid":identity["pid"],"workspace_id":identity["workspace_id"],"old_token_status":old_token_status,
         "before_phase":status["phase"],"before_seq":reference["last_event_seq"],"after_seq":snapshot["last_event_seq"],
         "members_before":members_before,"member_clear_ms":clear_at,"accepted":accepted,"repeated":repeated,
         "after_status":current_status,"before_kill_events":notes,"recovered_attempt_events":recovery_events,
         "event_seq":[e["seq"] for e in all_events]}
    with (stage/"evidence"/"l2-restart.json").open("x",encoding="utf-8") as stream:
        json.dump(evidence,stream,ensure_ascii=False,indent=2)

if __name__=="__main__":
    run(authorized(Path(sys.argv[1])))
