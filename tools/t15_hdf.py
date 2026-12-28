"""Cross-read HDF5 files using the bindings from the installed managed Python."""
import importlib
import importlib.util
import json
from pathlib import Path
import sys

for name in sys.argv[1:3]:
    importlib.import_module(name)

import cantera
import h5py
import psutil
import tables

assert sys.version_info[:3] == (3, 13, 3)
assert importlib.util.find_spec("ansys") is None
out = Path(sys.argv[3])
with h5py.File(out / "from-h5py.h5", "w") as file:
    file["history"] = [1, 2, 3]
with tables.open_file(out / "from-h5py.h5") as file:
    assert file.root.history[:].tolist() == [1, 2, 3]
with tables.open_file(out / "from-tables.h5", "w") as file:
    file.create_array("/", "history", [4, 5, 6])
with h5py.File(out / "from-tables.h5") as file:
    assert file["history"][:].tolist() == [4, 5, 6]

gas = cantera.Solution("h2o2.yaml")
paths = sorted({
    mapping.path for mapping in psutil.Process().memory_maps()
    if Path(mapping.path).suffix.lower() in {".dll", ".pyd", ".exe"}
})
print(json.dumps({
    "order": sys.argv[1:3], "executable": sys.executable, "python": sys.version,
    "h5py": h5py.__version__, "h5py_hdf5": h5py.version.hdf5_version,
    "tables": tables.__version__, "tables_hdf5": tables.get_hdf5_version(),
    "results": [[1, 2, 3], [4, 5, 6]], "cantera": cantera.__version__,
    "cantera_species": gas.n_species, "modules": paths
}))
