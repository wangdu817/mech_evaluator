"""Optional native bindings must never fabricate successful solver calls."""
import ctypes
import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from pyteck.respecth.backends import compatibility as compat
from pyteck.respecth.backends import native


def test_missing_optional_api_accepts_signature_but_fails_on_call():
    missing = set()
    library = compat.GasLibrary(SimpleNamespace(), missing)
    function = library.KINGetSurfaceSpeciesComposition
    function.restype = ctypes.c_int
    function.argtypes = [ctypes.POINTER(ctypes.c_int)]
    assert library.KINGetSurfaceSpeciesComposition is function
    assert function.restype is ctypes.c_int
    assert missing == {'KINGetSurfaceSpeciesComposition'}
    with pytest.raises(compat.UnsupportedNativeAPI, match='KINGetSurfaceSpeciesComposition') as error:
        function(ctypes.c_int(1))
    assert error.value.reason_code == 'unsupported_native_api'


def test_required_missing_api_is_not_stubbed():
    missing = set()
    library = compat.GasLibrary(SimpleNamespace(), missing)
    with pytest.raises(AttributeError, match='KINPreProcess'):
        library.KINPreProcess
    assert missing == set()


def test_existing_native_api_is_preserved_even_when_optional():
    native = lambda value: value + 1
    missing = set()
    library = compat.GasLibrary(SimpleNamespace(KINGetSurfaceSpeciesComposition=native), missing)
    assert library.KINGetSurfaceSpeciesComposition is native
    assert library.KINGetSurfaceSpeciesComposition(2) == 3
    assert missing == set()


@pytest.mark.parametrize('filename', ['KINeticsdll.dll', 'libKINetics.so'])
def test_only_chemkin_library_is_wrapped_and_loader_restored(monkeypatch, tmp_path, filename):
    native = SimpleNamespace()
    calls = []

    def original(name):
        calls.append(name)
        return native

    monkeypatch.setattr(ctypes.cdll, 'LoadLibrary', original)
    with compat.optional_bindings(set()):
        assert isinstance(ctypes.cdll.LoadLibrary(tmp_path / filename), compat.GasLibrary)
        assert ctypes.cdll.LoadLibrary('another.dll') is native
    assert ctypes.cdll.LoadLibrary is original
    assert calls == [tmp_path / filename, 'another.dll']


def test_loader_restored_after_import_error(monkeypatch):
    original = lambda name: SimpleNamespace()
    monkeypatch.setattr(ctypes.cdll, 'LoadLibrary', original)
    with pytest.raises(RuntimeError, match='import failed'):
        with compat.optional_bindings(set()):
            raise RuntimeError('import failed')
    assert ctypes.cdll.LoadLibrary is original


def test_loader_restored_after_native_load_error(monkeypatch):
    def original(name):
        raise OSError('bad native library')

    monkeypatch.setattr(ctypes.cdll, 'LoadLibrary', original)
    with pytest.raises(OSError, match='bad native library'):
        with compat.optional_bindings(set()):
            ctypes.cdll.LoadLibrary('KINeticsdll.dll')
    assert ctypes.cdll.LoadLibrary is original


def test_unsupported_package_version_never_loads_native_library(monkeypatch):
    monkeypatch.setattr(compat.importlib.metadata, 'version', lambda name: '0.3.0')
    monkeypatch.setattr(compat.importlib, 'import_module',
                        lambda name: pytest.fail('Native package must not be imported'))
    with pytest.raises(compat.UnsupportedNativeAPI, match='0.2.x'):
        compat.load_gas_core()


@pytest.fixture
def gas_response(monkeypatch):
    """Populate the same output arrays as the C response call, without a DLL."""
    response = SimpleNamespace(
        times=[0., .5], temperature=[300., 400.], pressure=[1e6, 2e6],
        volume=[2., 3.], fractions=np.array([[.2, .3], [.8, .7]]), code=0,
    )

    def extract(reactors, points, species, times, temperature, pressure, volume, fractions):
        assert (reactors.value, points.value, species.value) == (1, 2, 2)
        assert fractions.flags.f_contiguous
        times[:] = response.times
        temperature[:] = response.temperature
        pressure[:] = response.pressure
        volume[:] = response.volume
        fractions[:] = response.fractions
        return response.code

    for name in ('ansys', 'ansys.chemkin', 'ansys.chemkin.core'):
        module = ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    sys.modules['ansys.chemkin.core'].chemkin_wrapper = SimpleNamespace(
        chemkin=SimpleNamespace(KINAll0D_GetGasSolnResponse=extract))
    model = SimpleNamespace(get_solution_size=lambda: (1, 2), numbspecies=2,
                            reactormixture=SimpleNamespace())
    return response, model


def test_gas_history_preserves_native_state_and_applies_species_order(monkeypatch, gas_response):
    response, model = gas_response
    observed = []

    def snapshot(mixture, order):
        observed.append((mixture.temperature, mixture.pressure, mixture.volume,
                         mixture.y.copy(), order.copy()))
        return {'temperature': mixture.temperature, 'pressure': mixture.pressure / 10.,
                'volume': mixture.volume * 1e-6,
                'mole_fractions': mixture.y[order].copy(),
                'mass_fractions': mixture.y[order].copy(),
                'concentrations': mixture.y[order].copy() * 10.}

    monkeypatch.setattr(native, 'mixture_si', snapshot)
    history = native._gas_history(model, np.array([1, 0]))
    np.testing.assert_array_equal(history['time'], response.times)
    np.testing.assert_allclose(history['mass_fractions'], [[.8, .2], [.7, .3]])
    np.testing.assert_allclose(history['pressure'], [1e5, 2e5])
    np.testing.assert_allclose(history['volume'], [2e-6, 3e-6])
    for i, (temperature, pressure, volume, y, order) in enumerate(observed):
        assert temperature == response.temperature[i]
        assert pressure == response.pressure[i]
        assert volume == response.volume[i]
        np.testing.assert_array_equal(y, response.fractions[:, i])
        np.testing.assert_array_equal(order, [1, 0])


@pytest.mark.parametrize('invalid', [-.1, np.nan, np.inf])
def test_gas_history_rejects_raw_fractions_before_normalization(monkeypatch, gas_response, invalid):
    response, model = gas_response
    response.fractions[0, 0] = invalid
    monkeypatch.setattr(native, 'mixture_si',
                        lambda *args: pytest.fail('Invalid native values must not reach conversion'))
    with pytest.raises(native.NativeError, match='invalid native mass fractions'):
        native._gas_history(model, np.array([1, 0]))
    assert not hasattr(model.reactormixture, 'y')


def test_gas_history_rejects_native_extraction_error(gas_response):
    response, model = gas_response
    response.code = 17
    with pytest.raises(native.NativeError, match='gas solution extraction') as error:
        native._gas_history(model, [0, 1])
    assert error.value.native_return_code == 17


@pytest.mark.parametrize('times', [[.5, .5], [.5, 0.]])
def test_gas_history_rejects_nonmonotonic_time_before_conversion(monkeypatch, gas_response, times):
    response, model = gas_response
    response.times = times
    monkeypatch.setattr(native, 'mixture_si',
                        lambda *args: pytest.fail('Invalid time axis must not reach conversion'))
    with pytest.raises(native.NativeError, match='nonmonotonic'):
        native._gas_history(model, [0, 1])


@pytest.mark.parametrize('dimensions', [(0, 2), (2, 2), (1, 0)])
def test_gas_history_rejects_invalid_dimensions(gas_response, dimensions):
    _, model = gas_response
    model.get_solution_size = lambda: dimensions
    with pytest.raises(native.NativeError, match='dimensions'):
        native._gas_history(model, [0, 1])


def test_runtime_restrictions_block_unvalidated_v252_models():
    restrictions = native.runtime_restrictions(252)
    assert set(restrictions) == {'jsr', 'burner_profile'}
    assert 'access violation' in restrictions['jsr']
    assert '261' in restrictions['burner_profile']
    assert native.runtime_restrictions(261) == {}
