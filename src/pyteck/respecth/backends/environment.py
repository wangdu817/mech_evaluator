"""Safe discovery and opt-in native-library/permit probe."""
from pathlib import Path
import importlib.metadata
import os
import re
import tempfile
import math

from .config import validate_backend_config
from .process import NativeExecutionError, run_native


def _unavailable(code, reason, **kwargs):
    return dict(available=False, package_version='', chemkin_version='', installation='',
                capabilities={}, reason_code=code, reason=reason, **kwargs)


def doctor(options=None, timeout=30):
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        return _unavailable('invalid_config', 'Probe timeout must be finite and positive')
    try:
        options = validate_backend_config({'backend':'chemkin', 'chemkin': options or {}})['chemkin']
        package = importlib.metadata.version('ansys-chemkin-core')
    except importlib.metadata.PackageNotFoundError:
        return _unavailable('package_missing', 'Install the optional ansys-chemkin-core>=0.2,<0.3 package')
    except ValueError as exc:
        return _unavailable('invalid_config', str(exc))
    if not re.match(r'^0\.2(?:\.|$)', package):
        result = _unavailable('package_version', f'Unsupported PyChemkin version: {package}')
        result['package_version'] = package
        return result
    version = options.get('version') or os.environ.get('PYCK_CHEMKIN_VER')
    installations = {m.group(1): value for key, value in os.environ.items()
                     if (m := re.fullmatch(r'ANSYS(\d+)_DIR', key))}
    if options.get('ansys_dir'):
        installations[version] = options['ansys_dir']
    if not version and installations:
        version = max(installations, key=int)
    location = installations.get(version, '')
    if not location or not Path(location).is_dir():
        result = _unavailable('installation_missing', 'No selected ANSYSxxx_DIR installation exists')
        result['package_version'] = package
        return result
    platform_dir = 'chemkin.win64' if os.name=='nt' else 'chemkin.linuxx8664'
    if not (Path(location).parent/'reaction'/platform_dir).is_dir():
        return _unavailable('installation_missing', 'Selected Ansys installation has no Chemkin runtime')
    try:
        with tempfile.TemporaryDirectory(prefix='pyteck-ck-doctor-') as folder:
            result = run_native('probe', {}, dict(options, version=version), folder, timeout)
            result.pop('_execution', None)
        result.setdefault('package_version', package)
        result.setdefault('installation', str(Path(location)))
        if result.get('available') and version and str(result.get('chemkin_version','')) != str(version):
            # Public APIs may format the release as a descriptive version string.
            actual = str(result.get('chemkin_version',''))
            if not (str(version) in actual or (version[:2] in actual and version[-1] in actual)):
                result.update(available=False, reason_code='version_mismatch', reason='Native installation differs from selected release')
        return result
    except NativeExecutionError as exc:
        reason = str(exc)
        code = exc.reason_code
        if code == 'native_error':
            code = 'license_error' if 'licens' in reason.lower() else 'dll_load'
        result = _unavailable(code, reason)
        result.update(package_version=package, installation=str(Path(location)))
        return result
