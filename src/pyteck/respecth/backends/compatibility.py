"""Process-local bindings for optional PyChemkin 0.2 APIs on older runtimes.

No installed files or DLLs are modified. Missing functions may receive ctypes
signatures during import, but invoking one always fails explicitly.
"""
from contextlib import contextmanager
import ctypes
import importlib
import importlib.metadata
from pathlib import Path
import sys

VERSION = "1"
OPTIONAL_SYMBOLS = frozenset({
    'KINGetSurfaceSpeciesComposition', 'KINGetAllSpeciesEnthalpy',
    'KINGetBulkSpeciesSpecificHeat', 'KINGetSurfaceProductionRates',
    'KINGetSurfaceReactionRateParameters', 'KINGetSurfaceReactionString',
    'KINSetActEnergyForASurfaceReaction', 'KINSetAFactorForASurfaceReaction',
    'KINAll0D_GetEngineIMEP', 'KINAll0D_GetSIEngineKnockCA',
    'KINAll0D_GetGasHeatReleaseRate', 'KINAll0D_GetSurfaceHeatLossRate',
    'KINAll0D_GetSurfaceHeatReleaseRate', 'KINAll0D_GetSurfaceSolnResponse',
    'KINAll0D_GetSurfaceTemperature', 'KINAll0D_SetMaxInletSize',
    'KINGetGasMixtureSoundSpeed', 'KINGetGasMixtureThermicity',
    'KINRealGas_GetMixtureThermicity', 'KINShock_GetGasSolnResponse',
    'KINShock_GetGasStates', 'KINShock_GetInductLengths',
    'KINShock_GetInductLengthSize', 'KINShock_GetSolnResponseSize',
})


class UnsupportedNativeAPI(RuntimeError):
    reason_code = 'unsupported_native_api'


class MissingFunction:
    def __init__(self, name):
        self.name = name

    def __call__(self, *args, **kwargs):
        raise UnsupportedNativeAPI(f'Chemkin runtime does not export {self.name}; '
                                   'this operation requires a compatible runtime')


class GasLibrary:
    def __init__(self, library, missing):
        self.library, self.missing = library, missing
        self.functions = {}

    def __getattr__(self, name):
        try:
            return getattr(self.library, name)
        except AttributeError:
            if name not in OPTIONAL_SYMBOLS:
                raise
            self.missing.add(name)
            return self.functions.setdefault(name, MissingFunction(name))


@contextmanager
def optional_bindings(missing):
    original = ctypes.cdll.LoadLibrary

    def load(name):
        library = original(name)
        if Path(str(name)).name.lower() in {'kineticsdll.dll', 'libkinetics.so'}:
            return GasLibrary(library, missing)
        return library

    ctypes.cdll.LoadLibrary = load
    try:
        yield
    finally:
        ctypes.cdll.LoadLibrary = original


def load_gas_core():
    if not importlib.metadata.version('ansys-chemkin-core').startswith('0.2.'):
        raise UnsupportedNativeAPI('Gas compatibility requires PyChemkin 0.2.x')
    existing = sys.modules.get('ansys.chemkin.core')
    if existing is not None and hasattr(existing, '_pyteck_compatibility'):
        return existing
    missing = set()
    with optional_bindings(missing):
        core = importlib.import_module('ansys.chemkin.core')
    core._pyteck_compatibility = {
        'mode': 'gas_only', 'version': VERSION, 'missing_symbols': sorted(missing),
        'native_solvers_validated': False,
    }
    return core
