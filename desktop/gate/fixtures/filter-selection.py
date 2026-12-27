"""Read exact committed selection for one R3 fixture, with no workspace mutation."""
import json
from pathlib import Path
import sys

from restore import authorized, current

if __name__ == "__main__":
    stage = authorized(Path(sys.argv[1]))
    count = int(sys.argv[2])
    if count not in {169, 10000}:
        raise ValueError("Unknown scale fixture")
    client, owner = current(stage)
    sim_id = f"table-{count}"
    simulations = client.snapshot()["state"]["simulations"]
    simulation = next(row for row in simulations if row["simulation_id"] == sim_id)
    page = client.draft_selection_page(owner["project_id"], sim_id, edit_seq=simulation["edit_seq"],
        draft_ref=simulation["draft_ref"], scope_version=simulation["scope_version"],
        project_revision=simulation["logical_revision"], limit=10)
    if page["next_cursor"] is not None or not page["selection_known"]:
        raise ValueError("Expected a complete known diagnostic selection")
    print(json.dumps({"point_indices":sorted(row["point_index"] for row in page["rows"]),
                      "draft_ref":page["draft_ref"],"edit_seq":page["edit_seq"]}))
