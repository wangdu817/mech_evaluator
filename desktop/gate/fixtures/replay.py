"""Bind slot notification IDs to frozen PlanTask IDs through the committed case mapping."""
import argparse
from collections import Counter
import json
from pathlib import Path

def replay(data):
    tasks=data["tasks"]
    events=data["events"]
    by_action={key:[task["task_id"] for task in tasks if task["action"]==key] for key in "HFBQ"}
    planned=set().union(*map(set,by_action.values()))
    frozen_map={task["case_id"]:task["task_id"] for task in tasks}
    mapping=data.get("manifest_plan_tasks",{})
    mapping_valid=mapping==frozen_map and len(mapping)==len(tasks)
    partition_ok=(len(planned)==len(tasks) and all(
        len(by_action[key])==data["plan"]["totals"][key] for key in by_action)
        and len(tasks)==data["plan"]["totals"]["T"])
    dispatch=[event for event in events if event["code"]=="TaskDispatched"]
    commits=[event for event in events if event["code"]=="TaskCommitted"]
    slot_sends=Counter(e["task_id"] for e in dispatch)
    slot_commits=Counter(e["task_id"] for e in commits)
    plan_sends=Counter(mapping.get(e["case_id"]) for e in dispatch)
    plan_sends.pop(None,None)
    slot_to_case={e["task_id"]:e["case_id"] for e in dispatch}
    wrong_case=[e["task_id"] for e in dispatch if e["case_id"] not in mapping]
    wrong_case.extend(e["task_id"] for e in commits if slot_to_case.get(e["task_id"])!=e["case_id"])
    summaries={"T":len(tasks),**{key:len(value) for key,value in by_action.items()},
              "S":len(dispatch),"committed":len(commits)}
    generations={str(e["slot_id"]):sorted({x["slot_generation"] for x in dispatch if x["slot_id"]==e["slot_id"]}) for e in dispatch}
    return {"counts":summaries,"partition_ok":partition_ok and mapping_valid,"committed_plan_mapping_matches":mapping_valid,
            "task_outside_Q":sorted(set(plan_sends)-set(by_action["Q"])),"wrong_case":wrong_case,
            "duplicate_dispatch":[k for k,v in slot_sends.items() if v!=1],
            "duplicate_plan_task":[k for k,v in plan_sends.items() if v!=1],
            "duplicate_commit":[k for k,v in slot_commits.items() if v!=1],
            "committed_without_dispatch":sorted(set(slot_commits)-set(slot_sends)),
            "unexplained_new_tasks":sorted(set(by_action["Q"])-set(plan_sends)),
            "manifest_case_set_matches":set(slot_to_case.values())==set(data["submitted_cases"]),
            "distinct_slots":len(generations),"slot_generations":generations,
            "terminal_events":[e["seq"] for e in events if e["code"] in {"AttemptFinished","AttemptFailed"}]}

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("receipt",type=Path)
    arguments=p.parse_args()
    print(json.dumps(replay(json.loads(arguments.receipt.read_text(encoding="utf-8-sig"))),indent=2))
