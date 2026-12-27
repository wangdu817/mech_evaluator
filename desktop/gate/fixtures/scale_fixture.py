"""Register deterministic row-count fixtures without dispatching solves."""
import hashlib
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
from restore import authorized,current,REPO
from pyteck.respecth.workspace_entry import apply_config

def register(stage,count):
    client,owner=current(stage)
    root=client.identity.path
    source=REPO/"examples"/"respecth"/"synthetic-jsr.xml"
    tree=ET.parse(source)
    group=tree.find("./dataGroup")
    group.set("label",f"Gate {count} 行")
    for point in group.findall("dataPoint"):
        group.remove(point)
    for index in range(count):
        row=ET.SubElement(group,"dataPoint")
        ET.SubElement(row,"T_column").text=f"{700+index/25:.4f}"
        ET.SubElement(row,"obs0").text=".1"
        ET.SubElement(row,"obs1").text=".001"
    xml=root/"in"/f"gate-{count}.xml"
    if xml.exists():
        raise FileExistsError(xml)
    tree.write(xml,encoding="utf-8",xml_declaration=True)
    digest=hashlib.sha256(xml.read_bytes()).hexdigest()
    config={"schema_version":2,"datasets":[str(xml)],"mechanisms":[{"id":"m","path":str(root/"in"/"m.yaml")}],
            "output":str(root/"r"/f"scale-{count}"),"grid":{"enabled":False},"workers":2,
            "selector":{"datasets":[{"path":str(xml),"sha256":digest,"groups":{"dg1":[0,count-1]}}],"mechanisms":["m"]}}
    name=f"table-{count}"
    draft=apply_config(client,config,simulation_id=name,project_id=owner["project_id"])
    read=client.draft_selection_page(owner["project_id"],name,limit=20)
    return {"simulation_id":name,"rows":count,"xml_sha256":digest,"draft":draft,"initial_selection":read}

if __name__=="__main__":
    stage=authorized(Path(sys.argv[1]))
    data=[register(stage,n) for n in (169,10000)]
    with (stage/"evidence"/"scale-fixtures.json").open("x",encoding="utf-8") as stream:
        json.dump(data,stream,ensure_ascii=False,indent=2)
