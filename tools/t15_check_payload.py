"""Compare build outputs with the tracked modules and example tree byte for byte."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import tarfile
import zipfile


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("stage", type=Path)
args = parser.parse_args()
stage = args.stage.resolve()
fixed = ("src/pyteck/", "examples/respecth/")
with (stage / "evidence/tracked-before.csv").open(encoding="utf-8-sig", newline="") as fp:
    expected = {r["path"]: r["sha256"] for r in csv.DictReader(fp) if r["path"].startswith(fixed)}
assert any(name.startswith("src/pyteck/") for name in expected)
assert any(name.startswith("examples/respecth/") for name in expected)
wheel, = (stage / "dists").glob("*.whl")
sdist, = (stage / "dists").glob("*.tar.gz")
install = stage / "Workbench App/managed/core/0.1.0"
checks = {"wheel": [], "sdist": [], "installed": []}
with zipfile.ZipFile(wheel) as w, tarfile.open(sdist) as t:
    top, = {name.split("/")[0] for name in t.getnames()}
    docs_root, = {name.split("/")[0] for name in w.namelist() if ".data/data/share/pyteck/" in name}
    for name, sha256 in expected.items():
        is_code = name.startswith(fixed[0])
        wheel_name = name.removeprefix("src/") if is_code else f"{docs_root}/data/share/pyteck/{name}"
        install_name = install / ("app/" + name.removeprefix("src/") if is_code else name)
        sources = (
            ("wheel", lambda: w.read(wheel_name)),
            ("sdist", lambda: t.extractfile(f"{top}/{name}").read()),
            ("installed", install_name.read_bytes),
        )
        for label, read in sources:
            try:
                if hashlib.sha256(read()).hexdigest() != sha256:
                    checks[label].append({"path": name, "status": "byte_mismatch"})
            except (KeyError, FileNotFoundError):
                checks[label].append({"path": name, "status": "missing"})
report = {"expected_count": len(expected), "examples": sum(n.startswith(fixed[1]) for n in expected),
          "wheel": wheel.name, "sdist": sdist.name, "differences": checks}
(stage / "evidence/payload.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
if any(checks.values()):
    raise SystemExit(1)
