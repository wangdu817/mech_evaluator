"""Keep UI process state and workspace selection local to each test."""
import os
import sys
from pathlib import Path
from stat import S_ISDIR, S_ISREG

import pytest


@pytest.fixture(autouse=True)
def isolate_process_state():
    environment = os.environ.copy()
    main = sys.modules['__main__']
    attributes = {key: getattr(main, key, None) for key in ('__file__', '__spec__')}
    yield
    os.environ.clear()
    os.environ.update(environment)
    sys.modules['__main__'] = main
    for key, value in attributes.items():
        setattr(main, key, value)


def pytest_addoption(parser):
    parser.addoption(
        "--local-library-root", type=Path, metavar="PATH",
        help="run local_library tests against an explicitly supplied read-only input directory",
    )


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "local_library: requires external experiment or mechanism files"
    )


@pytest.fixture(scope="session")
def local_library_root(pytestconfig):
    root = pytestconfig.getoption("--local-library-root")
    if root is None:
        pytest.skip("local_library: supply --local-library-root PATH to enable")
    root = root.resolve()
    try:
        is_directory = S_ISDIR(root.stat().st_mode)
    except FileNotFoundError:
        pytest.skip(f"local_library: input directory unavailable: {root}")
    if not is_directory:
        pytest.fail(f"local_library: input root is not a directory: {root}")
    return root


@pytest.fixture
def local_library_file(local_library_root):
    def resolve(relative_path):
        path = local_library_root / relative_path
        try:
            is_file = S_ISREG(path.stat().st_mode)
        except FileNotFoundError:
            pytest.skip(f"local_library: input file unavailable: {relative_path}")
        if not is_file:
            pytest.fail(f"local_library: expected a regular input file: {relative_path}")
        return path

    return resolve
