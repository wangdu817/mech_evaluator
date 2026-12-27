"""Win32 private-byte sampling on one fixed host and one verified L2 identity."""
import argparse
import csv
import ctypes as C
from ctypes import wintypes as W
from datetime import datetime,timezone
import json
from pathlib import Path
import time
import psutil
from restore import authorized,current

class ProcessEntry(C.Structure):
    _fields_=[("size",W.DWORD),("uses",W.DWORD),("pid",W.DWORD),("heap",C.c_size_t),("module",W.DWORD),
              ("threads",W.DWORD),("parent",W.DWORD),("priority",W.LONG),("flags",W.DWORD),("exe",W.WCHAR*260)]
class ProcessMemory(C.Structure):
    _fields_=[("size",W.DWORD),("faults",W.DWORD)]+[(name,C.c_size_t) for name in (
        "peak_working","working","peak_pool","pool","peak_nonpaged","nonpaged","pagefile","peak_pagefile","private")]
class CommitInfo(C.Structure):
    _fields_=[("size",W.DWORD)]+[(name,C.c_size_t) for name in (
        "total","limit","peak","physical","available","cache","kernel","paged","nonpaged","page"
    )]+[("handles",W.DWORD),("processes",W.DWORD),("threads",W.DWORD)]

kernel=C.WinDLL("kernel32",use_last_error=True)
psapi=C.WinDLL("psapi",use_last_error=True)
def signature(api,name,result,parameters):
    call=getattr(api,name);call.restype=result;call.argtypes=parameters
    return call

create_snapshot=signature(kernel,"CreateToolhelp32Snapshot",W.HANDLE,[W.DWORD,W.DWORD])
first_process=signature(kernel,"Process32FirstW",W.BOOL,[W.HANDLE,C.POINTER(ProcessEntry)])
next_process=signature(kernel,"Process32NextW",W.BOOL,[W.HANDLE,C.POINTER(ProcessEntry)])
close=signature(kernel,"CloseHandle",W.BOOL,[W.HANDLE])
open_process=signature(kernel,"OpenProcess",W.HANDLE,[W.DWORD,W.BOOL,W.DWORD])
process_memory=signature(psapi,"GetProcessMemoryInfo",W.BOOL,[W.HANDLE,C.POINTER(ProcessMemory),W.DWORD])
process_handles=signature(kernel,"GetProcessHandleCount",W.BOOL,[W.HANDLE,C.POINTER(W.DWORD)])
process_times=signature(kernel,"GetProcessTimes",W.BOOL,[W.HANDLE,*[C.POINTER(W.FILETIME)]*4])
performance_info=signature(psapi,"GetPerformanceInfo",W.BOOL,[C.POINTER(CommitInfo),W.DWORD])

def process_map():
    snapshot=create_snapshot(2,0)
    if snapshot==C.c_void_p(-1).value:
        raise C.WinError(C.get_last_error())
    try:
        item=ProcessEntry()
        item.size=C.sizeof(item)
        if not first_process(snapshot,C.byref(item)):
            raise C.WinError(C.get_last_error())
        parent={}
        while True:
            parent[item.pid]=(item.parent,item.exe)
            if not next_process(snapshot,C.byref(item)):
                return parent
    finally:
        close(snapshot)

def get_member(pid,parent,role,image):
    handle=open_process(0x1000,False,pid)
    if not handle:
        raise C.WinError(C.get_last_error())
    try:
        memory=ProcessMemory()
        memory.size=C.sizeof(memory)
        created,ended,kernel,user=(W.FILETIME() for _ in range(4))
        handles=W.DWORD()
        if not (process_memory(handle,C.byref(memory),memory.size) and process_handles(handle,C.byref(handles)) and
                process_times(handle,C.byref(created),C.byref(ended),C.byref(kernel),C.byref(user))):
            raise C.WinError(C.get_last_error())
        birth=((created.dwHighDateTime<<32)+created.dwLowDateTime-116444736000000000)/1e7
        return {"pid":pid,"birth":birth,"parent":parent,"role":role,"image":image,
                "private":memory.private,"working":memory.working,"handles":handles.value}
    finally:
        close(handle)

def sample(host,server):
    records=process_map()
    children={}
    for pid,(parent,_) in records.items():
        if pid and pid!=parent:
            children.setdefault(parent,[]).append(pid)
    result={}
    problems=[]
    for root,role,descendant,birth in (host,server):
        pending=[(root,role)]
        visited=set()
        while pending:
            pid,kind=pending.pop()
            if pid in visited:
                continue
            visited.add(pid)
            try:
                parent,image=records[pid]
                item=get_member(pid,parent,kind,image)
                if pid==root and abs(item["birth"]-birth)>.005:
                    raise ValueError("Original process no longer owns this PID")
                result[(pid,item["birth"])]=item
                pending.extend((child,descendant) for child in children.get(pid,()))
            except (KeyError,ValueError,OSError) as failure:
                problems.append(f"{kind}:{pid}:{type(failure).__name__}")
    if not any(row["role"]=="webview" and row["image"].lower()=="msedgewebview2.exe" for row in result.values()):
        problems.append("No dedicated WebView2 process")
    stats=CommitInfo()
    stats.size=C.sizeof(stats)
    if performance_info(C.byref(stats),stats.size):
        available,commit=stats.available*stats.page,(stats.limit-stats.total)*stats.page
    else:
        available=commit=None
        problems.append("No physical/commit receipt")
    return list(result.values()),problems,available,commit

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("stage",type=Path)
    p.add_argument("--host-pid",type=int,required=True)
    p.add_argument("--phase",choices=("idle","rows10000","two_slots","baseline","after_100"),required=True)
    p.add_argument("--duration",type=float,default=60)
    p.add_argument("--layer",required=True)
    a=p.parse_args()
    stage=authorized(a.stage)
    state=json.loads((stage/"restore.json").read_text(encoding="utf-8"))
    host=psutil.Process(a.host_pid)
    if not Path(host.exe()).resolve().is_relative_to(stage) or not 0<a.duration<=600:
        raise SystemExit("Process or duration outside fixture")
    client,_=current(stage)
    discovery,_=client._credentials()
    if state["l2_pid"]!=discovery["pid"]:
        raise SystemExit("L2 PID does not match authenticated discovery")
    before=client.snapshot()
    if a.phase in {"idle","baseline","after_100"} and before["state"]["active_attempt_count"]:
        raise SystemExit("Expected idle L2")
    desktop=(host.pid,"host","webview",host.create_time())
    service=(discovery["pid"],"l2","worker",discovery["process_start"])
    filename=stage/"evidence"/"memory.csv"
    new=not filename.exists()
    start=time.perf_counter_ns()
    with filename.open("a",encoding="utf-8",newline="") as stream:
        fields=("layer","phase","session","tick","target_ns","sample_ns","scan_end_ns","elapsed_ms",
            "expected_host","expected_l2","private_total","handle_total","system_available","system_commit_available",
            "complete","members","why")
        writer=csv.DictWriter(stream,fieldnames=fields)
        if new:writer.writeheader()
        for tick in range(round(a.duration*10)+1):
            target=start+tick*100_000_000
            time.sleep(max(0,(target-time.perf_counter_ns())/1e9))
            when=time.perf_counter_ns()
            members,problems,available,commit=sample(desktop,service)
            writer.writerow({"layer":a.layer,"phase":a.phase,"session":start,"tick":tick,"target_ns":target,
                "sample_ns":when,"scan_end_ns":time.perf_counter_ns(),"elapsed_ms":(when-start)/1e6,
                "expected_host":host.pid,"expected_l2":service[0],"private_total":sum(m["private"] for m in members),
                "handle_total":sum(m["handles"] for m in members),"system_available":available,
                "system_commit_available":commit,"complete":not problems,"members":json.dumps(members,separators=(",",":")),
                "why":", ".join(problems)})
            if tick%10==0:
                stream.flush()
    after=client.snapshot()
    with (stage/"evidence"/"memory-sessions.jsonl").open("a",encoding="utf-8") as stream:
        print(json.dumps({"session":start,"phase":a.phase,"layer":a.layer,"duration":a.duration,
            "before_active":before["state"]["active_attempt_count"],"after_active":after["state"]["active_attempt_count"],
            "before_seq":before["last_event_seq"],"after_seq":after["last_event_seq"],
            "completed_utc":datetime.now(timezone.utc).isoformat()}),file=stream)
