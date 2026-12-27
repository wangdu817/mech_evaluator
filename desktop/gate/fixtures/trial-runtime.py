"""Build and probe the developer trial's private CPython distribution from installed distributions."""

import argparse
import hashlib
from importlib import import_module, metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import sys

ROOTS = ("pyyaml", "pint", "numpy", "tables", "pyked", "scipy", "cantera", "h5py",
         "matplotlib", "psutil", "threadpoolctl", "cryptography")

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def checked_root(text):
    stage = Path(text).resolve(strict=True)
    if stage.parent != Path(r"E:\ptwork\runs").resolve() or not re.fullmatch(r"t085-r3-[a-z0-9-]+", stage.name):
        raise ValueError("Use a dedicated R3 stage")
    return stage

def copy_distributions(site):
    from packaging.requirements import Requirement
    available = sys.path
    waiting = list(ROOTS)
    shipped = {}
    while waiting:
        name = waiting.pop()
        key = re.sub("[-_.]+", "-", name.lower())
        if key in shipped:
            continue
        dist = metadata.distribution(name)
        if not dist.files:
            raise RuntimeError(f"Wheel RECORD missing {name}")
        origin = Path(dist.locate_file("")).resolve(strict=True)
        if not any(Path(p).resolve() == origin for p in available) or origin.name != "site-packages":
            raise RuntimeError(f"Unexpected distribution origin for {name}")
        for file in dist.files:
            rel = Path(str(file))
            if rel.is_absolute() or ".." in rel.parts or "__pycache__" in rel.parts or rel.suffix in (".pyc",".pth"):
                continue
            src = (origin / rel).resolve(strict=True)
            if not src.is_relative_to(origin):
                raise RuntimeError(f"Distribution file escapes its origin: {name}/{rel}")
            output = site / rel
            output.parent.mkdir(parents=True, exist_ok=True)
            if output.is_file():
                if digest(output) != digest(src):
                    raise RuntimeError(f"Two distributions disagree on {rel}")
            else:
                shutil.copyfile(src,output)
        shipped[key] = {"version":dist.version,"origin":str(origin)}
        for spec in dist.requires or ():
            relation = Requirement(spec)
            if relation.marker is None or relation.marker.evaluate({"extra":""}):
                waiting.append(relation.name)
    return shipped

def build(stage, repo):
    if sys.version_info[:3] != (3,13,3) or struct.calcsize("P") != 8:
        raise RuntimeError("Expected CPython 3.13.3 x64")
    runtime = stage/"managed"/"cpython-3.13.3"
    runtime.mkdir(parents=True)
    base=Path(sys.base_prefix).resolve(strict=True)
    for file in ("python.exe","python313.dll","python3.dll","vcruntime140.dll","vcruntime140_1.dll","LICENSE.txt"):
        shutil.copyfile(base/file,runtime/file)
    omit=shutil.ignore_patterns("__pycache__","*.pyc","site-packages","test","tests","ensurepip","turtledemo","idlelib")
    for directory in ("DLLs","Lib"):
        shutil.copytree(base/directory,runtime/directory,ignore=omit)
    site=runtime/"Lib"/"site-packages"
    site.mkdir()
    shipped=copy_distributions(site)
    shutil.copytree(repo/"src",runtime/"app",ignore=shutil.ignore_patterns("__pycache__","*.pyc","*.egg-info"))
    (runtime/"python313._pth").write_text(".\nDLLs\nLib\nLib/site-packages\napp\n",encoding="ascii")
    files={p.relative_to(runtime).as_posix():digest(p) for p in sorted(runtime.rglob("*")) if p.is_file()}
    receipt={"python":platform.python_version(),"architecture":"x64","distribution_versions":shipped,
             "runtime":str(runtime),"file_sha256":files}
    with (stage/"evidence"/"managed-python.json").open("x",encoding="utf-8") as output:
        json.dump(receipt,output,indent=2)

def probe(stage, order):
    if not sys.flags.isolated or not sys.flags.no_user_site:
        raise RuntimeError("The trial Python must ignore user site and external PYTHONPATH")
    runtime=Path(sys.executable).resolve().parent
    if not runtime.is_relative_to(stage/"managed"):
        raise RuntimeError("Probe requires the managed interpreter")
    for path in sys.path:
        if not Path(path).resolve().is_relative_to(runtime):
            raise RuntimeError("External Python module path")
    for library in order:
        import_module(library)
    h5py, tables = sys.modules["h5py"], sys.modules["tables"]
    import cantera
    import psutil
    out=stage/"offline"/("hdf5-"+order[0]+".h5")
    values=[1,2,3]
    with h5py.File(out,"x") as hdf:
        hdf["from_h5py"]=values
    with tables.open_file(out,mode="a") as hdf:
        read_tables=hdf.root.from_h5py[:].tolist()
        hdf.create_array("/","from_tables",values)
    with h5py.File(out,"r") as hdf:
        read_h5py=hdf["from_tables"][:].tolist()
    if read_tables!=values or read_h5py!=values:
        raise RuntimeError("HDF5 cross-library roundtrip differed")
    gas=cantera.Solution("h2o2.yaml")
    modules=sorted({m.path for m in psutil.Process().memory_maps(grouped=True)
                    if "hdf5" in Path(m.path).name.lower() or Path(m.path).suffix.lower()==".pyd"
                    and any(n in m.path.lower() for n in ("h5py","tables"))})
    if not modules or not all(Path(m).resolve().is_relative_to(runtime) for m in modules):
        raise RuntimeError("HDF5 modules are missing or outside managed Python")
    return {"order":list(order),"python":platform.python_version(),"read_back_h5py":read_h5py,
            "read_back_tables":read_tables,"h5py_hdf5":h5py.version.hdf5_version,
            "tables_hdf5":tables.hdf5_version,"native_modules":modules,"roundtrip_sha256":digest(out),
            "cantera":cantera.__version__,"cantera_species":gas.n_species}

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("stage")
    parser.add_argument("mode",choices=("stage","h5py-first","tables-first"))
    parser.add_argument("--repo",type=Path)
    args=parser.parse_args()
    stage=checked_root(args.stage)
    if args.mode=="stage":
        build(stage,args.repo.resolve(strict=True))
    else:
        order=("h5py","tables") if args.mode=="h5py-first" else ("tables","h5py")
        print(json.dumps(probe(stage,order),ensure_ascii=False))
