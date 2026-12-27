"""Recompute T08.5 evidence without writing to the repository, workspace, or receipt root."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys



PERFORMANCE = {
    "cold_start": (5000,8000,20,10000), "cold_first_install": (5000,8000,1,10000),
    "filter":(80,200,100,None),"filter_clear":(80,200,100,None),"scroll_frame":(17,33,1000,None),
    "bulk_check":(80,200,100,None),"switch_simulation":(150,400,100,None),
    "switch_result":(150,400,100,None),"host_restart":(2000,5000,100,None),
    "host_force_kill":(2000,5000,20,None),
}
MEMORY = {"idle":750*2**20,"rows10000":5*2**28,"two_slots":3*2**30,"growth":100*2**20}

def result(name,status,reason,**stuff):
    return {"item":name,"status":status,"reason":reason,**stuff}

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()

def load(root,name):
    path=root/name
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() and path.stat().st_size else None

def jsonl(root,name):
    path=root/name
    return [json.loads(line.lstrip("\ufeff")) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()] if path.is_file() else []

def table(path):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig",newline="") as stream:
        return list(csv.DictReader(stream))

def quantile(values,p):
    return sorted(values)[math.ceil(p*len(values))-1] if values else None

def plots(root):
    data=load(root,"visual-capture.json") or []
    cells=[]
    for mode in ("compare_light","publish_light","dark_maximized","export_dialog"):
        record=next((row for row in data if row["mode"]==mode),None)
        if not record:
            cells.append(result(mode,"HOLD","No native screenshot receipt"))
            continue
        path=root/Path(record["name"]).name
        with path.open("rb") as stream:
            header=stream.read(24)
        width,height=struct.unpack(">II",header[16:24])
        ok=(header[:8]==b"\x89PNG\r\n\x1a\n" and (width,height)==(record["width"],record["height"]) and
            digest(path)==record["sha256"] and record["pid"]>0)
        if mode=="dark_maximized":
            ok=ok and bool(re.search(r"A · \d+/\d+",record["observed_control"]))
        cells.append(result(mode,"PASS" if ok else "FAIL","Native screenshot artifact and captured-window receipt",
                            dpi=record["dpi"],sha256=record["sha256"],artifact=path.name,observed_control=record.get("observed_control")))
    return cells


HEAD = "a2400ea09cb75c0b06c026e85b1e072a53ec964a"
SEALED = "771490ed1a82e559ddd5778373a1a2cf64890844ab84db69a8ce32d5a870f5eb"
TOOL_SOURCE_SHA1 = {
    "nsis-3.zip": "057e83c7d82462ec394af76c87d06733605543d4",
    "nsis_tauri_utils.dll": "b053b2e5fdb97257954c8f935d80964f056520ae",
}
B_REASON = {
    "B1": "T15: 独立 Win10 22H2 与 Win11 150% DPI 样本",
    "B2": "T15: 独立冷镜像重启和首装",
    "B3": "T15: 实体多屏及跨屏缩放",
    "B4": "T15: 无开发工具的断网干净 VM",
    "B5": "T15: 三位真人交叉耗时研究",
    "B6": "T15: 期刊物理字体和 TIFF",
}
MISSING = (
    "gui_six_zero_three", "out_of_order_render_100", "desktop_cli_writes_20",
    "archived_A_all_B_states", "zero_environment_probes", "running_A_l1_kill_resume_no_gaps",
    "job_forced_teardown_and_neighbor", "retired_token_port_replacement", "redirect_and_system_pac",
)

def is_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value.lower()) is not None

def evidence_file(root, name, expected):
    if not isinstance(name, str) or not is_digest(expected):
        return None
    candidate = root / name
    if not candidate.is_file() or not candidate.resolve().is_relative_to(root.resolve()):
        return None
    return candidate if digest(candidate) == expected.lower() else None

def check_integrity(root, integrity_path, repo=None):
    manifest = root / "respecth_pre_t085_r3_baseline_sha256.txt"
    rows = [r for r in table(integrity_path) if r["scope"] == "baseline"]
    if not manifest.is_file() or digest(manifest) != SEALED:
        return result("sealed_baseline", "HOLD", "缺少匹配发布给本卡的封存原本", baseline_count=len(rows))
    expected = {}
    for line in manifest.read_text(encoding="utf-8-sig").splitlines():
        match = re.fullmatch(r"([a-fA-F0-9]{64})\s+\*?(.+)", line)
        if match:
            expected[match[2].replace("\\", "/")] = match[1].lower()
    seen = {
        r["path"].replace("\\", "/"): (r["expected_sha256"].lower(), r["actual_sha256"].lower())
        for r in rows
    }
    changed = [p for p in expected if seen.get(p) != (expected[p], expected[p])]
    if repo:
        for path, frozen_hash in expected.items():
            if evidence_file(repo,path,frozen_hash) is None and path not in changed:
                changed.append(path)
    complete = len(rows) == len(expected) == len(seen) == 311 and seen.keys() == expected.keys()
    return result("sealed_baseline", "PASS" if complete and not changed else "FAIL",
                  "对照 311 项封存原本重算报告覆盖与差异", baseline_count=len(rows), changed=changed)

def performance_evidence(root, cell, runs, present, actions):
    action, data, layer = cell["item"], cell["dataset"], cell["layer"]
    p50_limit, p95_limit, minimum, single = PERFORMANCE[action]
    key = (action, data, layer)
    observed = [r for r in actions if (r.get("action"), r.get("dataset"), r.get("layer")) == key]
    trial_keys, duplicates, bad_frames, measurements = set(), 0, 0, []
    diagnostics = 0
    for row in observed:
        if row.get("warmup") in (True, "True", "true"):
            continue
        run, sample = row.get("run_id"), row.get("sample_id")
        frozen = runs.get(run)
        trace = present.get((run, sample))
        if not frozen or not sample or row.get("exe_sha256", "").lower() != frozen["host_sha256"].lower():
            diagnostics += 1
            continue
        same_input = row.get("input_frame_id") and row.get("clock_hz") == frozen["clock_hz"]
        if not same_input:
            diagnostics += 1
            continue
        identity = (run, sample)
        if action == "cold_start":
            identity = ("boot", row.get("boot_id"))
            if not identity[1]:
                diagnostics += 1
                continue
        if identity in trial_keys:
            duplicates += 1
        trial_keys.add(identity)
        if row.get("outcome") in {"timeout", "wrong-frame", "failed"}:
            bad_frames += 1
            continue
        if not trace or not trace_matches(root, trace, row, frozen):
            diagnostics += 1
            continue
        elapsed = 1000 * (trace["present_qpc"] - row["monotonic_start"]) / frozen["clock_hz"]
        measurements.append(elapsed)
    p50, p95 = quantile(measurements, .50), quantile(measurements, .95)
    max_ms = max(measurements, default=None)
    enough = len(measurements) >= minimum
    exceeded = max_ms is not None and single is not None and max_ms > single
    failed = bool(bad_frames or duplicates or exceeded or
                  (enough and action != "cold_first_install" and (p50 > p50_limit or p95 > p95_limit)))
    return result(action, "FAIL" if failed else "PASS" if enough else "HOLD",
                  "从绑定冻结物与原始呈现时间戳重算",
                  layer=layer, dataset=data, n=len(measurements), minimum_samples=minimum,
                  unqualified_samples=diagnostics, failed_samples=bad_frames, duplicate_samples=duplicates,
                  p50_ms=p50, p95_ms=p95, max_ms=max_ms,
                  limits_ms={"p50": p50_limit if action != "cold_first_install" else None,
                             "p95": p95_limit if action != "cold_first_install" else None, "single": single})

def trace_matches(root, trace, row, frozen):
    if (trace.get("input_frame_id") != row["input_frame_id"] or trace.get("provider") != "Microsoft-Windows-Dwm-Core" or
        trace.get("host_pid") != row.get("host_pid") or not isinstance(row.get("host_pid"), int) or
        trace.get("host_birth") != row.get("host_birth") or not row.get("host_birth") or
        trace.get("surface_id") != row.get("surface_id") or not row.get("surface_id") or
        trace.get("expected_state") != row.get("expected_state") or not row.get("expected_state") or
        trace.get("visible_state") != row["expected_state"] or trace.get("clock_hz") != frozen["clock_hz"] or
        trace.get("host_sha256", "").lower() != frozen["host_sha256"].lower() or
        trace.get("core_sha256", "").lower() != frozen["core_sha256"].lower() or
        trace.get("fixture_sha256", "").lower() != frozen["fixture_sha256"].lower() or
        trace.get("driver_sha256", "").lower() != frozen["driver_sha256"].lower()):
        return False
    tick, start = trace.get("present_qpc"), row.get("monotonic_start")
    if type(tick) is not int or type(start) is not int or not frozen["freeze_qpc"] < start <= tick:
        return False
    for artifact in ("etl", "recording", "frame"):
        linked = evidence_file(root, trace.get(artifact+"_path"), trace.get(artifact+"_sha256"))
        suffix = {"etl":{".etl"},"recording":{".mp4",".mkv",".mov"},"frame":{".png"}}[artifact]
        if linked is None or linked.stat().st_size == 0 or linked.suffix.lower() not in suffix:
            return False
        if artifact=="frame":
            with linked.open("rb") as stream:
                if stream.read(8)!=b"\x89PNG\r\n\x1a\n":
                    return False
    if trace.get("capture_id") != frozen.get("capture_id") or type(trace.get("recording_frame_index")) is not int:
        return False
    return trace["recording_frame_index"] >= 0

def frozen_runs(root):
    records = {}
    for row in jsonl(root, "qualified-run-freeze.jsonl"):
        if not isinstance(row.get("run_id"), str) or row["run_id"] in records:
            raise ValueError("Duplicate or missing formal run identity")
        if (row.get("head") == HEAD and row.get("layer") == "win11-100" and row.get("dpi") == 96 and
            type(row.get("freeze_qpc")) is int and type(row.get("clock_hz")) is int and row["clock_hz"] > 0 and
            row.get("capture_id") and all(evidence_file(root, row.get(key+"_path"), row.get(key+"_sha256"))
                for key in ("host", "core", "fixture", "driver"))):
            records[row["run_id"]] = row
    return records

def read_memory(root):
    grouped = defaultdict(list)
    for item in table(root/"memory.csv"):
        grouped[item["session"]].append(item)
    windows = {}
    for name, rows in grouped.items():
        totals, handles, ticks, identities, both_slots = [], [], [], [], []
        valid = True
        for index, row in enumerate(rows):
            members = json.loads(row["members"])
            uid = {(m["pid"],m["birth"]) for m in members}
            roles = {m["role"] for m in members}
            private_sum = sum(m["private"] for m in members)
            handle_sum = sum(m["handles"] for m in members)
            now = int(row["sample_ns"])
            valid &= (row["layer"] == "win11-100" and row["phase"] == rows[0]["phase"] and
                      int(row["tick"]) == index and row["complete"].lower() == "true" and
                      abs(now-int(row["target_ns"])) <= 50_000_000 and
                      int(row["scan_end_ns"])-now <= 100_000_000 and
                      (not ticks or now > ticks[-1] and now-ticks[-1] <= 150_000_000) and
                      len(uid) == len(members) and {"host","l2","webview"} <= roles and
                      all(m["private"] >= 0 and m["handles"] >= 0 and m["working"] >= 0 for m in members) and
                      int(row["system_commit_available"]) > 0 and int(row["system_available"]) > 0 and
                      private_sum == int(row["private_total"]) and handle_sum == int(row["handle_total"]))
            totals.append(private_sum)
            handles.append(handle_sum)
            ticks.append(now)
            identities.append(tuple(sorted((m["role"], m["pid"], m["birth"]) for m in members if m["role"] in {"host","l2"})))
            both_slots.append(sum(m["role"] == "worker" for m in members) >= 2)
        windows[name] = dict(valid=valid and len(set(identities)) == 1, ticks=ticks, phase=rows[0]["phase"],
                             private=totals, handles=handles, identity=identities[0], both_slots=both_slots)
    return windows

def has_frozen_fixture(root, name, exe_sha256, driver_sha256, fixture):
    if not isinstance(name,str) or Path(name).name!=name:
        return False
    receipt=load(root,name) or {}
    return (receipt.get("head")==HEAD and is_digest(exe_sha256) and
            receipt.get("exe",{}).get("sha256","").lower()==exe_sha256.lower() and
            any(tool["name"]==fixture and (driver_sha256 is None or tool["sha256"].lower()==driver_sha256.lower())
                for tool in receipt.get("tools",[])))

def memory_cell(root, name, windows):
    pairs = load(root, "memory-windows-r3.json") or []
    if name in {"memory_growth","sustained_handles"}:
        for entry in pairs:
            if entry.get("phase") != "paired":
                continue
            if not has_frozen_fixture(root,entry.get("freeze_file"),entry.get("exe_sha256"),
                                      entry.get("driver_sha256"),"memory-cycle.ps1"):
                continue
            first, last = (windows.get(str(entry.get(k))) for k in ("baseline","after_100"))
            cycles = entry.get("cycles") or []
            if not first or not last or not first["valid"] or not last["valid"] or first["identity"] != last["identity"]:
                continue
            if any(w["ticks"][-1]-w["ticks"][0] < 59_950_000_000 or len(w["ticks"]) < 600 for w in (first,last)):
                continue
            if len(cycles) != 100 or len({r["id"] for r in cycles}) != 100 or not all(
                first["ticks"][-1] < r["away_ns"] < r["return_ns"] < last["ticks"][0]-60_000_000_000
                and r["before_objects"] == r["returned_objects"] == entry["objects"] for r in cycles):
                continue
            if name == "memory_growth":
                growth=quantile(last["private"],.50)-quantile(first["private"],.50)
                return result(name,"PASS" if growth<=MEMORY["growth"] else "FAIL","同状态双窗 100 轮前后中位数差",
                              delta_bytes=growth,limit_bytes=MEMORY["growth"])
            handles=last["handles"]
            bins=[quantile(handles[i:i+100],.5) for i in range(0,600,100)]
            persistent=all(a<=b for a,b in zip(bins,bins[1:])) and bins[-1]-bins[0]>2
            delta=quantile(handles,.50)-quantile(first["handles"],.50)
            return result(name,"FAIL" if persistent or delta>2 else "PASS","配对窗句柄差与末窗六段趋势",
                          delta_handles=delta,ten_second_medians=bins)
        return result(name,"HOLD","缺少同身份、同状态、100 轮配对和前后各 60 秒的覆盖")
    phase=name.removeprefix("memory_")
    eligible=[]
    for entry in pairs:
        if entry.get("phase")!=phase:
            continue
        window=windows.get(str(entry.get("session")))
        if not window or not window["valid"] or window["phase"]!=phase:
            continue
        start,stop=entry.get("action_start_ns"),entry.get("action_end_ns")
        if type(start) is not int or type(stop) is not int or not window["ticks"][0]<=start<stop<=window["ticks"][-1]:
            continue
        if phase=="two_slots":
            accepted=entry.get("accepted",{})
            terminal=entry.get("terminal",{})
            if (not any(window["both_slots"]) or
                entry.get("attempt_ids")!=[accepted.get("attempt_id")] or
                terminal.get("attempt_id")!=accepted.get("attempt_id") or terminal.get("phase")!="completed" or
                terminal.get("committed",0)<48 or not has_frozen_fixture(root,entry.get("freeze_file"),
                    entry.get("exe_sha256"),entry.get("driver_sha256"),"memory-solve.py")):
                continue
            if not (load(root,entry["freeze_file"]) or {}).get("python_core"):
                continue
        if phase=="rows10000" and (not {"filter","filter_clear","bulk_check","scroll_frame","switch_simulation","switch_result"}
                <= {row.get("action") for row in entry.get("actions",[])} or entry.get("row_count")!=10000):
            continue
        eligible.append(max(window["private"]))
    if not eligible:
        return result(name,"HOLD","缺少覆盖完整窗口的 100 ms 同时采样和关联动作")
    peak=max(eligible)
    return result(name,"PASS" if peak<=MEMORY[phase] else "FAIL","同时采样的 Private Bytes 总峰值",
                  peak_bytes=peak,limit_bytes=MEMORY[phase])

def idle_evidence(root, windows):
    samples=[]
    for meta in jsonl(root,"memory-sessions.jsonl"):
        window=windows.get(str(meta["session"]))
        if (not window or not window["valid"] or window["phase"] not in {"idle","baseline"} or
            meta["before_active"]!=0 or meta["after_active"]!=0 or meta["before_seq"]!=meta["after_seq"] or
            len(window["ticks"])<600 or window["ticks"][-1]-window["ticks"][0]<59_950_000_000):
            continue
        samples.append(max(window["private"]))
    if not samples:
        return result("memory_idle","HOLD","缺少 60 秒无活动的完整持有窗口")
    peak=max(samples)
    return result("memory_idle","PASS" if peak<=MEMORY["idle"] else "FAIL","60 秒无求解空闲窗口",
                  peak_bytes=peak,limit_bytes=MEMORY["idle"],windows=len(samples))

def filter_cell(root, name):
    data = load(root, "filter-native.json") or {}
    dataset = name.rsplit("_",1)[-1]
    entry = next((row for row in data.get("datasets", []) if row.get("dataset")==dataset), None)
    if not entry or entry.get("outcome") != "observed" or not has_frozen_fixture(
        root,"freeze-r3-filter-a2.json",data.get("exe_sha256"),None,"filter-native.ps1"
    ):
        return result(name,"HOLD","缺少完整 UIA 回执或匹配的预冻结身份", diagnostic=entry)
    n = int(dataset)
    expected = {
        "zero": (0,n,n), "partial": (1,n,n-1), "latest": (1,n,n-1), "clear": (n,n,0),
    }
    actual = {}
    focus_ids = set()
    for row in entry["actions"]:
        request,count = row["input"],row["count"]
        match = re.fullmatch(r"工况筛选计数 (\d+) 命中 · (\d+) 已选 · 隐藏 (\d+)",count["name"])
        if (not match or count["automation_id"]!="scope-filter-count" or request["edit_automation_id"]!="scope-filter" or
            not request["focus_runtime_id"] or request["expected_value"]!=request["value"] or row["action"] in actual):
            return result(name,"FAIL","焦点、ValuePattern 或计数控件身份不一致")
        focus_ids.add(request["focus_runtime_id"])
        actual[row["action"]] = tuple(map(int, match.groups()))
    if data.get("dpi")!=96 or len(focus_ids)!=1 or actual!=expected or not entry["before_ids"] or entry["before_ids"]!=entry["after_ids"]:
        return result(name,"FAIL","计数或可见行身份差异",actual=actual,expected=expected)
    proof=entry.get("selection_changes")
    if not proof:
        return result(name,"HOLD","四段计数和可见身份相符，缺少筛选集勾选、撤销及父态回执",observed=actual)
    valid=(proof["before_hidden_ids"]==proof["after_hidden_ids"]==[0,n-1] and
           len(proof["selected_visible_ids"])==1 and proof["selected_visible_ids"]==proof["expected_visible_ids"] and
           proof["before_undo_ids"]=="all" and proof["after_undo_ids"]==proof["original_ids"]==[0,n-1] and
           proof["registered"]["point_indices"]==[0,1,n-1] and
           proof["undo_counts"]["name"]==f"工况筛选计数 {n} 命中 · 2 已选 · 隐藏 0" and
           proof["before_subset"]["name"]=="工况筛选计数 1 命中 · 2 已选 · 隐藏 2" and
           proof["after_subset"]["name"]=="工况筛选计数 1 命中 · 3 已选 · 隐藏 2" and
           proof["toggle_sequence"]==["Indeterminate","On","Indeterminate"])
    return result(name,"PASS" if valid else "FAIL","从 UIA ID 列表、状态和严格三数重算",observed=actual)

def collect_faults(root):
    return {name:jsonl(root, name+".jsonl") for name in MISSING}

def event_sequence(events):
    values=[e["seq"] for e in events]
    return list(range(values[0],values[-1]+1))==values if values else False

def partition(row):
    target=set(row["T"])
    sets=[set(row[k]) for k in "HFBQ"]
    return len(row["T"])==len(target)==sum(map(len,sets)) and set.union(*sets)==target and (
        all(len(row[key])==len(values) for key,values in zip("HFBQ",sets)) and
        len(row["S"])==len(set(row["S"])) and set(row["S"])<=sets[-1] and
        (row.get("cancelled") is True or set(row["S"])==sets[-1]))

def fault_detail(name, trials):
    if name=="gui_six_zero_three":
        ready=len(trials)>=3
        valid=([len(t["S"]) for t in trials[:3]]==[6,0,3] and
               all(partition(t) and t["input_source"]=="native_uia" for t in trials) and
               any(t.get("case")=="hit-900K" and (len(t["T"]),len(t["H"]),len(t["Q"]))==(6,1,5) for t in trials) and
               any(t.get("case")=="cancelled-densification" and len(t["T"])==2 and t["densified_ids"]==[] for t in trials))
    elif name=="out_of_order_render_100":
        ready=len(trials)>=100
        valid=all(t["replies"]==list(reversed(sorted(t["replies"]))) and len(set(t["replies"]))>=2 and
            t["rendered_gen"]==max(t["replies"]) and t["old_confirm_requests"]==[] and
            t["old_plan_key"]!=t["generation_key"] and (t["status"],t["code"])==(409,"PlanStale") and
            t["dispatch_ids"]==[] for t in trials)
    elif name=="desktop_cli_writes_20":
        required={"claim","delete","save","stale","lock-exit","disk-full","hardlink","sync","old-cancel","derive","other-workspace"}
        by=Counter(t["case"] for t in trials)
        ready=all(by[case]>=20 for case in required)
        valid=all(t["desktop_pid"]!=t["cli_pid"] and t["lost_writes"]==[] and t["wrong_pid_terminations"]==[] and
           (t["case"]=="other-workspace" and t["workspace_a"]!=t["workspace_b"] or
           t["case"]!="other-workspace" and t["workspace_a"]==t["workspace_b"] and
           t["committed_writes"]<=1 and t["conflict_status"] in {409,423}) for t in trials)
    elif name=="archived_A_all_B_states":
        ready={t["b_state"] for t in trials}>={"zero","partial","failed","cancelled","completed"}
        valid=all(t["a_ref_before"]==t["a_ref_after"] and t["a_hash_before"]==t["a_hash_after"] and
                  t["old_workspace"]!=t["new_workspace"] and t["c_attachment_changes"]==[] for t in trials)
    elif name=="zero_environment_probes":
        ready={t["action"] for t in trials}>={"view","score","redraw","compare"}
        valid=all(t["archive_before"]==t["archive_after"] and t["source_before"]==t["source_after"] and
                  t["process_probe_calls"]==[] and t["solver_launches"]==[] and t["read_result_id"]==t["expected_result_id"]
                  for t in trials)
    elif name=="running_A_l1_kill_resume_no_gaps":
        ready=len(trials)>=20
        valid=all(t["kill_argv"]==["taskkill.exe","/F","/PID",str(t["old_host_pid"])] and
                  t["old_host_pid"]!=t["new_host_pid"] and t["l2_before"]==t["l2_after"] and
                  t["attempt_before"]==t["attempt_after"] and t["committed_after"]>t["committed_before"] and
                  event_sequence(t["replayed"]) and t["replayed"][0]["seq"]==t["ack_before"]+1 and
                  t["replayed"][-1]["seq"]>=t["fence_after"] and len(t["dispatch_ids"])==len(set(t["dispatch_ids"])) and
                  len(t["terminal_ids"])==len(set(t["terminal_ids"])) for t in trials)
    elif name=="job_forced_teardown_and_neighbor":
        required={"cancel","timeout","skip","memory","crash","parent","duplicate-handle","l2-kill","missing-receipt"}
        ready={t["case"] for t in trials}>=required
        valid=all(len(set(t["slot_a_tasks"]))>=24 and len(set(t["slot_b_tasks"]))>=24 and
                  len(set(t["slot_generations"]))>=3 and max(t["reuse_counts"])<=8 and
                  t["forced_empty_ms"]<=5000 and t["cooperative_ms"]<=30000 and
                  t["remaining_members"]==[] and t["neighbor_killed"]==[] and t["unknown_autorun"]==[] for t in trials)
    else:
        required=({"retired-rpc","retired-sse","port-replacement-rpc","port-replacement-sse"}
                  if name=="retired_token_port_replacement" else {"redirect-rpc","redirect-sse","pac-rpc","pac-sse","pac-reconnect"})
        ready={t["case"] for t in trials}>=required
        valid=all(t["result"] in {"Unauthorized","Forbidden","CertificateRejected","RedirectRejected","ReadyViaLoopback"} and
                  t["proxy_business_requests"]==[] and t["rejected_peer_auth_headers"]==[] and
                  t["unauthorized_dispatches"]==[] and t["log_credential_matches"]==[] for t in trials)
    return ready,valid

def fault_cell(name,trials):
    if not trials:
        return result(name,"HOLD","缺少可重算的 R3 原始矩阵",trials=0)
    keys=[t.get("trial_id") for t in trials]
    if not all(isinstance(key,str) and key for key in keys) or len(set(keys))!=len(keys):
        return result(name,"FAIL","回执身份缺失或重复")
    try:
        ready,valid=fault_detail(name,trials)
    except (KeyError, TypeError, ValueError, IndexError):
        return result(name,"HOLD","回执字段或覆盖不足，无法独立复算",trials=len(trials))
    return result(name,"PASS" if ready and valid else "FAIL" if ready else "HOLD",
                  "逐轮重算对象、计数、水位和证据矩阵",trials=len(trials))

def theme_cell(root,name):
    normal=load(root,"windows-system-appearance.json") or []
    modes={
        "system_light_dark_first_frame":{"light","dark"},
        "windows_11_mica":{"light","dark","transparency_off","transparency_restored"},
        "windows_11_high_contrast":{"hc_on","hc_off"},
    }[name]
    rows=[row for row in normal if row.get("operation") in modes and row.get("theme_override") is None and
          row.get("dpi")==96 and evidence_file(root,row.get("recording_path"),row.get("recording_sha256"))]
    if {row["operation"] for row in rows}!=modes:
        return result(name,"HOLD","缺少系统状态与对应录像，调试主题截图不计入")
    observations=[frame for row in rows for frame in row["visible_frames"]]
    if not observations or any(not row["visible_frames"] for row in rows):
        return result(name,"HOLD","缺少逐帧主题标记")
    ok=all(frame["theme"]==row["expected_theme"] and not frame["white_flash"] for row in rows for frame in row["visible_frames"])
    if name=="windows_11_mica":
        ok &= all(frame["dwm_material"]==("solid" if row["operation"]=="transparency_off" else "mica")
                  for row in rows for frame in row["visible_frames"])
    if name=="windows_11_high_contrast":
        ok &= all(row["system_high_contrast"]==(row["operation"]=="hc_on") and row["keyboard_failures"]==[] and
                  row["screen_reader_missing"]==[] and row["layout_failures"]==[] for row in rows)
    return result(name,"PASS" if ok else "FAIL","真实系统状态、DWM 和逐帧观察",frames=len(observations))

def package_cell(root):
    bundle=load(root,"bundle-run.json")
    if not bundle:
        return result("offline_trial_package","HOLD","构建回执未齐")
    if bundle.get("exit_code")!=0:
        return result("offline_trial_package","FAIL","隔离 -Bundle -Release 构建失败", log="bundle-attempt.log")
    developer_trial=load(root,"developer-install.json")
    if not developer_trial:
        return result("offline_trial_package","HOLD","Release 安装物已有，缺少隔离试装、受管运行时和卸载回执")
    if developer_trial.get("error"):
        return result("offline_trial_package","FAIL","本机隔离试装未完成",error=developer_trial["error"])
    artifact=evidence_file(root,developer_trial.get("installer_file"),developer_trial.get("installer_sha256"))
    hdf=developer_trial.get("hdf5_runs",[])
    tools=load(root,"nsis-tools.json") or []
    digests={row["path"].replace(chr(92),"/").rsplit("/",1)[-1]:row["sha1"].lower() for row in tools}
    webview=load(root,"webview2-runtime.json") or {}
    cleanup=load(root,"developer-trial-cleanup.json") or {}
    ok=(artifact is not None and artifact.stat().st_size==developer_trial.get("installer_size") and
        all(digests.get(k)==v for k,v in TOOL_SOURCE_SHA1.items()) and
        webview.get("signature")==developer_trial.get("webview2_signature")=="Valid" and
        is_digest(webview.get("sha256")) and webview["sha256"]==developer_trial.get("webview2_sha256") and
        (not developer_trial.get("registration_after") or cleanup.get("removed_after_owned_trial") is True and
         developer_trial["registration_after"]==[cleanup.get("key")]) and
        developer_trial["python_version"].startswith("3.13.") and
        len(hdf)==2 and {tuple(r["order"]) for r in hdf}=={("h5py","tables"),("tables","h5py")} and
        all(r["read_back_h5py"]==r["read_back_tables"]==[1,2,3] and r["native_modules"] for r in hdf) and
        developer_trial["install_exit"]==developer_trial["uninstall_exit"]==0 and
        developer_trial["l2_ready_seq"]>=0 and developer_trial["native_authenticated"] and
        developer_trial["installed_exe_sha256"]==developer_trial["bundled_exe_sha256"] and
        developer_trial["l2_survived_frontend_exit"] is True and developer_trial["l2_after_shutdown"]==[] and developer_trial["preserved_before"]==developer_trial["preserved_after"] and
        developer_trial["exe_after_uninstall"] is False)
    return result("offline_trial_package","PASS" if ok else "FAIL","独立校验 NSIS、试装、双库交叉读回及卸载保数据")

def run_report(root, integrity_csv, repo=None):
    matrix=load(Path(__file__).parent,"gate-cells-r3.json")
    if Counter(c["bucket"] for c in matrix)!=Counter(A=33,B=57) or len({
        (c["item"],c["layer"],c["dataset"]) for c in matrix
    })!=90:
        raise ValueError("Audit matrix identity differs")
    frame_samples=table(root/"frames.csv")
    for frame in frame_samples:
        for field in ("clock_hz","monotonic_start","monotonic_end","host_pid"):
            if frame.get(field,"").isdigit():
                frame[field]=int(frame[field])
    actions=jsonl(root,"cold.jsonl")+jsonl(root,"actions.jsonl")+frame_samples
    runs=frozen_runs(root)
    present={}
    for row in jsonl(root,"present-frames.jsonl"):
        key=(row["run_id"],row["sample_id"])
        if key in present:
            present[key]=None
        else:
            present[key]=row
    memory=read_memory(root)
    faults=collect_faults(root)
    entries=[]
    for cell in matrix:
        name,group=cell["item"],cell["group"]
        if cell["bucket"]=="B":
            scored=result(name,"HOLD",B_REASON[group])
        elif group=="A1":
            scored=performance_evidence(root,cell,runs,present,actions)
        elif group=="A2":
            scored=filter_cell(root,name)
        elif group=="A7":
            scored=memory_cell(root,name,memory)
        elif group=="A8":
            scored=theme_cell(root,name)
        else:
            scored=fault_cell(name,faults[name])
        entries.append({k:cell[k] for k in ("bucket","group","layer","dataset")} | scored)
    integrity=check_integrity(root,integrity_csv,repo)
    package=package_cell(root)
    visuals=plots(root)
    first=next(row for row in visuals if row["item"]=="compare_light")
    if first["status"]=="PASS" and first["observed_control"]!="四层工况树 · 工况已加载":
        first.update(status="FAIL", reason="对比图截图未等到工况树读完")
    counts={bucket:dict(Counter(r["status"] for r in entries if r["bucket"]==bucket)) for bucket in ("A","B")}
    required=[integrity,package,*visuals,*[row for row in entries if row["bucket"]=="A"]]
    status="FAIL" if any(c["status"]=="FAIL" for c in required) else "HOLD" if any(
        c["status"]=="HOLD" for c in required) else "PASS"
    return dict(card="T08.5",revision="r3",status=status,T09_unlocked=status=="PASS",bucket_counts=counts,
                integrity=integrity,trial_package=package,visual_artifacts=visuals,idle_memory=idle_evidence(root,memory),cells=entries,
                raw_sha256={p.relative_to(root).as_posix():digest(p) for p in sorted(root.rglob("*")) if p.is_file()})

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("raw_root",type=Path)
    parser.add_argument("integrity_csv",type=Path)
    parser.add_argument("--repo",type=Path,help="Rehash the sealed baseline from the original read-only checkout")
    args=parser.parse_args()
    report=run_report(args.raw_root,args.integrity_csv,args.repo)
    print(json.dumps(report,ensure_ascii=False,indent=2))
    sys.exit({"FAIL":1,"HOLD":2,"PASS":0}[report["status"]])
