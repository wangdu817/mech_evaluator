"""Replay the cross-function suite using code from a fresh NSIS installation."""
import argparse
import importlib.util
from pathlib import Path
import sys

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("stage", type=Path)
parser.add_argument("alternate_temp", nargs="?")
args = parser.parse_args()
root = args.stage.resolve()
installed = root / "Workbench App" / "managed/core/0.1.0"
assert Path(sys.executable).is_relative_to(installed)
sys.path.extend(str(root / name) for name in ("test-deps", "test-more", "guard"))
import sitecustomize
import pytest
import pyteck
import streamlit

assert Path(pyteck.__file__).is_relative_to(installed), pyteck.__file__
assert Path(streamlit.__file__).is_relative_to(installed), streamlit.__file__
assert importlib.util.find_spec("ansys") is None
print("Installed package:", pyteck.__file__, flush=True)
sys.path.append(str(root))


class InstalledPaths:
    def pytest_collection_modifyitems(self, items):
        for item in items:
            if item.module.__name__.endswith("test_t03_app"):
                item.module.SCRIPT = installed / "app/pyteck/respecth/app.py"
                item.module.REPO = installed


files = [
    "tests/test_t03_app.py",
    "tests/test_t05a_service.py",
    "tests/test_t05b_controlled.py::test_completed_count_recycles_before_ninth_and_seventeenth",
    "tests/test_t05b_controlled.py::test_stale_attempt_cannot_cancel_current_generation",
    "tests/test_t05b_controlled.py::test_dispatch_without_receipt_stays_indeterminate",
    "tests/test_t05c_business.py::test_real_frozen_dispatch_cache_and_recompute",
    "tests/test_t05c_business.py::test_revisions_fast_edit_and_old_control",
    "tests/test_t05c_business.py::test_completed_source_race_runs_postprocess_in_copy",
    "tests/test_t05c_business.py::test_managed_streamlit_submits_same_frozen_plan",
    "tests/test_t05c_business.py::test_long_output_failure_keeps_first_cause",
    "tests/test_t07_project_v3.py::test_legacy_unknown_selection_and_upgrade_preserve_files",
    "tests/test_t08_result_package.py",
    "tests/test_t08_offline_postprocess.py",
    "tests/test_t11_workload.py",
    "tests/test_t12b_solver_settings.py",
]
sys.exit(pytest.main(
    ["-v", "-p", "no:cacheprovider", "--basetemp", str(root / (args.alternate_temp or "i")), *files],
    plugins=[InstalledPaths()],
))
