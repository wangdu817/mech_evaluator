"""Inspect wheel/sdist, then import from the wheel extraction rather than source."""
from pathlib import Path
import json
import os
import subprocess
import sys
import uuid
import tarfile
import zipfile

root = Path(__file__).resolve().parents[1]
wheel = next((root/'dist').glob('*.whl'))
sdist = next((root/'dist').glob('*.tar.gz'))
required = [p.relative_to(root/'src').as_posix() for p in (root/'src/pyteck').rglob('*.py')]
destination = root/'.cache/wheel-install'/uuid.uuid4().hex
destination.mkdir(parents=True)
with zipfile.ZipFile(wheel) as package:
    names = package.namelist()
    for name in required:
        assert name in names
    assert 'pyteck/respecth/cache_compatibility.json' in names
    assert 'pyteck/simulation.py' in names and 'pyteck/eval_model.py' in names
    assert 'pyteck/gas_io.py' in names and 'pyteck/path_io.py' in names
    package.extractall(destination)
with tarfile.open(sdist) as package:
    names = package.getnames()
    for suffix in ('SPEC.md', 'README_ReSpecTh.md', 'docs/validation/ACCEPTANCE.md', 'UPSTREAM.json',
                   'start.ps1', 'setup.ps1', '一键启动.bat', 'tools/launch_ui.py', 'DELIVERY.md', 'examples/respecth/demo.yaml', 'tools/acceptance_smoke.py', '.streamlit/config.toml', 'docs/validation/NATIVE_ANALYSIS_VALIDATION.md'):
        assert any(name.endswith('/'+suffix) for name in names)
env = os.environ.copy()
env['PYTHONPATH'] = str(destination)
check = subprocess.run([sys.executable, '-c',
    "import pathlib, pyteck; from pyteck.respecth import load_experiment; "
    "assert pathlib.Path(pyteck.__file__).resolve().is_relative_to(pathlib.Path(__import__('sys').argv[1]).resolve()); "
    "assert load_experiment(__import__('sys').argv[2]).kind == 'pfr'; print(pyteck.__file__)",
    str(destination), str(root/'examples/respecth/synthetic-pfr.xml')],
    cwd=destination, env=env, text=True, capture_output=True, check=True)
report = {'wheel': wheel.name, 'sdist': sdist.name, 'extension_modules': len(required),
          'upstream_modules_present': True, 'wheel_import_path': check.stdout.strip(), 'parse_from_wheel': True}
(root/'docs/delivery/package-smoke.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(report, ensure_ascii=False))
