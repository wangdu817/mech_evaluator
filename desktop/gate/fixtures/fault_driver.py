"""Exercise real isolated L2 authentication, plan fencing and result derivation."""
from contextlib import closing
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from restore import authorized, current
from pyteck.respecth.workspace_client import _HTTPSHandler, _PinnedHTTPS
from pyteck.respecth.workspace_entry import apply_config, result_ref, submit, write
from pyteck.respecth.workspace_protocol import WorkspaceError, encode

def receipt(stage, name, value):
    path = stage / "evidence" / name
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
    return path

def auth(stage):
    client, _ = current(stage)
    discovery, token = client._credentials()
    authority = f"127.0.0.1:{discovery['port']}"
    watermark = client.snapshot()["last_event_seq"]
    context = _HTTPSHandler(discovery["cert_pin"])._context
    rows = []
    checks = [
        ("foreign_host", 403, {"Host": "localhost"}, {}),
        ("duplicate_host", 403, {}, {"Host": authority}),
        ("foreign_origin", 403, {}, {"Origin": "https://gate.invalid"}),
        ("null_origin", 403, {}, {"Origin": "null"}),
        ("missing_auth", 401, {"Authorization": None}, {}),
        ("incorrect_token", 401, {"Authorization": "Bearer " + ("A" if token[0] != "A" else "B") + token[1:]}, {}),
        ("wrong_workspace", 403, {"X-Workspace-ID": "0" * 32}, {}),
        ("wrong_instance", 403, {"X-Instance-ID": "0" * 32}, {}),
        ("simple_form", 400, {"Content-Type": "application/x-www-form-urlencoded"}, {}),
    ]
    for channel in ("rpc", "events"):
        for case, expected, replacements, extra in checks:
            if channel == "events" and case == "simple_form":
                continue
            headers = {
                "Host": authority, "Authorization": "Bearer " + token,
                "X-Workspace-ID": discovery["workspace_id"], "X-Instance-ID": discovery["instance_id"],
            }
            if channel == "rpc":
                key = "auth.rejection"
                params = dict.fromkeys(("project_id", "simulation_id", "plan_id", "config_digest",
                    "run_id", "attempt_id", "idempotency_key", "expected_revision"))
                params.update(protocol_version=1, workspace_id=discovery["workspace_id"],
                              instance_id=discovery["instance_id"], request_id=key, payload={})
                body = b"x=a" if case == "simple_form" else encode(
                    {"jsonrpc": "2.0", "id": key, "method": "workspace.snapshot", "params": params})
                headers.update({"Content-Type": "application/json", "Content-Length":str(len(body))})
            else:
                body = None
                headers["Last-Event-ID"] = str(watermark)
            headers.update(replacements)
            with closing(_PinnedHTTPS(authority, pin=discovery["cert_pin"], context=context, timeout=5)) as connection:
                connection.putrequest("POST" if body else "GET", "/v1/"+channel, skip_host=True)
                for name, value in list(headers.items()) + list(extra.items()):
                    if value is not None:
                        connection.putheader(name, value)
                connection.endheaders(body)
                with connection.getresponse() as response:
                    if response.getheader("Content-Type") == "application/json":
                        response_bytes = response.read(1048577)
                        payload = json.loads(response_bytes)
                    else:
                        response_bytes = b""
                        payload = {}
                    rows.append({"transport":channel,"case":case,"expected_status":expected,
                                 "actual_status":response.status,"code":payload.get("error",{}).get("message"),
                                 "business_payload": "result" in payload or response.status == 200,
                                 "secret_present_in_response":token.encode() in response_bytes})
    after = client.snapshot()["last_event_seq"]
    receipt(stage, "auth-l2.json", {"samples":rows,"watermark_before":watermark,"watermark_after":after})

def collect_pages(client, args, method="plan.page"):
    rows, cursor = [], None
    while True:
        page = client.call(method, **args, payload={"cursor":cursor,"limit":128})
        rows.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            return rows

def freeze_run(stage):
    client, sim = current(stage)
    evidence = json.loads((stage/"evidence"/"visual-result.json").read_text(encoding="utf-8"))
    plan, attempt = evidence["plan"], evidence["accepted"]
    plan_args = {key:plan[key] for key in ("project_id","simulation_id","plan_id","config_digest","expected_revision")}
    tasks = collect_pages(client, plan_args)
    root = client.identity.path
    events = [json.loads(line) for line in (root/".pyteck"/"state"/"l2"/"events.jsonl").read_bytes().splitlines()]
    records = [event for event in events if event.get("attempt_id") == attempt["attempt_id"]]
    manifest = json.loads((root/attempt["output_ref"]/"manifest.json").read_text(encoding="utf-8"))
    receipt(stage, "replay-attempt-input.json", {"plan":plan,"tasks":tasks,"attempt":attempt,
        "events":records,"manifest_plan_tasks":manifest["plan_tasks"],"submitted_cases":manifest["submitted_cases"],"results":manifest["results"],
        "terminal":evidence["completed"]})

def prepare_plan(stage):
    client, owner = current(stage)
    root = client.identity.path
    path= root/"v"/"p1.xml"
    selected = hashlib.sha256(path.read_bytes()).hexdigest()
    identity = {"project_id":owner["project_id"],"simulation_id":"gate-fast"}
    mechanisms = [{"id":f"M{i:02d}", "path":str(root/"v"/f"M{i:02d}.yaml")} for i in (1,2)]
    config = {"schema_version":2,"datasets":[str(path)],"mechanisms":mechanisms,"workers":2,"grid":{"enabled":False},
              "output":str(root/"r"/"fast"),
              "selector":{"datasets":[{"path":str(path),"sha256":selected,"groups":{"p1":[0,1,2]}}],
                          "mechanisms":["M01","M02"]}}
    register = apply_config(client, config, **identity)
    parent = "root"
    for _ in range(3):
        branch = client.call("scope.page", **identity, payload={"parent_id":parent})
        parent = branch["items"][0]["id"]
    leaves = [item["row"] for item in client.call("scope.page", **identity, payload={"parent_id":parent})["items"]]
    return client, identity, register, leaves

def plans(stage, iterations):
    client, identity, register, leaves = prepare_plan(stage)
    checked = lambda draft: write(client,"plan.check",**identity,expected_revision=draft["expected_revision"],
                                  payload={"edit_seq":draft["edit_seq"],"operation":"start","force":False,"source_ref":None})
    stale, timeline = [], []
    stamp = client.snapshot()["last_event_seq"]
    t = time.monotonic_ns()
    for i in range(iterations):
        old = checked(register)
        desired = leaves[:3] if i == 0 else [leaves[i % 3]]
        new = write(client, "draft.apply", **identity,expected_revision=register["expected_revision"],
                    payload={"edit_seq":register["edit_seq"]+1,"draft":{"base_ref":register["draft_ref"],
                        "rows":desired,"mechanism_ids":["M01"],"settings":{}}})
        try:
            accepted = submit(client,{**old,**identity,"operation":"start"},key=f"t085-stale-{i}")
        except WorkspaceError as failure:
            accepted = {"status":failure.status,"code":failure.code,"rpc":failure.rpc_code}
        stale.append({"round":i,"old_plan":old["plan_id"],"old_seq":old["edit_seq"],
                      "new_seq":new["edit_seq"],"old_count":old["totals"]["T"],"result":accepted})
        register = new
        if i == 0:
            next_plan = checked(register)
            timeline = [old, next_plan]
    after = client.snapshot()["last_event_seq"]
    events = [json.loads(line) for line in (client.identity.path/".pyteck"/"state"/"l2"/"events.jsonl").read_bytes().splitlines()]
    scope = [e for e in events if stamp < e["seq"] <= after and
             e.get("simulation_id") == identity["simulation_id"] and e["code"] == "AttemptAccepted"]
    receipt(stage,"fast-edits.json",{"samples":stale,"six_three":timeline,"unexpected_acceptance":scope,
                                   "elapsed_ns":time.monotonic_ns()-t,"raw_source":"separate real L2 client"})

def offline(stage):
    client, _ = current(stage)
    before=client.snapshot()["last_event_seq"]
    path=client.identity.path/"exchange"/"standalone.ptresult.zip"
    def checksum():
        with path.open("rb") as stream:
            return hashlib.file_digest(stream,"sha256").hexdigest()
    original=checksum()
    data=json.loads((stage/"evidence"/"visual-result.json").read_text(encoding="utf-8"))
    ref=result_ref(data["result"])
    score=write(client,"result.score",payload=ref)
    redraw=write(client,"result.redraw",payload=ref)
    compare=client.call("result.compare",payload={**ref,"other":result_ref(redraw),"limit":128})
    after=client.snapshot()["last_event_seq"]
    events=[json.loads(line) for line in (client.identity.path/".pyteck"/"state"/"l2"/"events.jsonl").read_bytes().splitlines()]
    receipt(stage,"offline-c.json",{"before_sha":original,"after_sha":checksum(),"score":score,"redraw":redraw,
        "compare_total":compare["total"],"events":[item for item in events if before < item["seq"] <= after]})

def locks(stage, rounds):
    client,_=current(stage)
    rows=[]
    for i in range(rounds):
        child=subprocess.run([sys.executable,"-B","-m","pyteck.respecth.workspace_service",str(client.identity.path)],
                             capture_output=True,text=True,encoding="utf-8",timeout=15,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        rows.append({"round":i,"exit":child.returncode,"locked":"423 WorkspaceLocked" in child.stderr,
                     "service_still_accessible":bool(client.snapshot()["workspace_id"])})
    receipt(stage,"l2-locks.json",rows)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("stage",type=Path)
    parser.add_argument("test",choices=("auth","replay","plans","offline","locks"))
    parser.add_argument("--rounds",type=int)
    opts=parser.parse_args()
    stage=authorized(opts.stage)
    if opts.test=="plans":
        plans(stage,opts.rounds or 100)
    elif opts.test=="locks":
        locks(stage,opts.rounds or 20)
    else:
        {"auth":auth,"replay":freeze_run,"offline":offline}[opts.test](stage)
