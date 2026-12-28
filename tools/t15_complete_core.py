"""Complete the managed interpreter with the locked desktop runtime closure."""

import argparse
from importlib.metadata import distributions
import json
from pathlib import Path
from shutil import copy2

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("core", type=Path)
parser.add_argument("wheel_site", type=Path)
parser.add_argument("receipt", type=Path)
args = parser.parse_args()
site = (args.core / "Lib/site-packages").resolve()
source = args.wheel_site.resolve()
installed = {canonicalize_name(x.metadata["Name"]): x for x in distributions(path=[str(site)])}
available = {canonicalize_name(x.metadata["Name"]): x for x in distributions(path=[str(source)])}
selected = {}
to_visit = [Requirement("streamlit==1.65.0")]
copied = []
while to_visit:
    req = to_visit.pop()
    if req.marker and not req.marker.evaluate({"extra": ""}):
        continue
    name = canonicalize_name(req.name)
    dist = installed.get(name) or available.get(name)
    if dist is None or not req.specifier.contains(dist.version, prereleases=True):
        raise SystemExit(f"Unsatisfied managed dependency: {req}")
    if name in selected:
        continue
    selected[name] = dist.version
    to_visit.extend(Requirement(dependency) for dependency in dist.requires or ())
    if name in installed:
        continue
    for file in dist.files or ():
        path = (source / file).resolve()
        if not path.is_relative_to(source) or path.suffix == ".pyc":
            continue
        target = site / path.relative_to(source)
        if target.is_file():
            if path.read_bytes() != target.read_bytes():
                raise SystemExit(f"Conflicting managed dependency file: {target.relative_to(site)}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        copy2(path, target)
    copied.append(name)
args.receipt.write_text(json.dumps({"resolved": selected, "added": copied}, indent=2), encoding="utf-8")
