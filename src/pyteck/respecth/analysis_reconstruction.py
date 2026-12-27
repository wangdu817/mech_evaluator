"""Rebuild discarded trajectories only for the requested diagnostic job."""
from contextlib import contextmanager
from pathlib import Path
from dataclasses import replace
import tempfile
import numpy as np
import h5py
from . import analysis
from .compact_storage import history_level
from .models import digest, file_hash
from .solvers import simulate_case,Cancelled


class ReconstructionRequired(ValueError):
    def __init__(self, preview):
        self.preview = preview
        super().__init__("Trajectory reconstruction requires explicit confirmation of its preview")


def preview_reconstruction(case, result):
    """Estimate work from stored metadata without backend discovery or a trial solve."""
    path = Path(result.history_path) if result.history_path else None
    level, bound = "absent", None
    if path is not None:
        before = file_hash(path)
        with h5py.File(path, "r") as history:
            level = history_level(history)
        bound = file_hash(path)
        if before != bound:
            raise ValueError("History changed during reconstruction preview")
    needed = int(level in {"sampled", "endpoints", "absent"})
    case_id = getattr(case, "id", result.case_id)
    return {"case_id": case_id, "history_level": level, "solve_count": needed,
            "requires_confirmation": bool(needed),
            "cost": {"unit": "solver_case", "count": needed, "wall_seconds_estimate": None},
            "confirmation": digest([case_id, getattr(case, "kind", None), case.config, bound,
                                    getattr(result, "predictions", {})]) if needed else None}


@contextmanager
def full_trajectory(case, result, cancel_file=None, *, confirmation=None):
    preview = preview_reconstruction(case, result)
    if not preview["requires_confirmation"]:
        yield result
        return
    if confirmation is None or confirmation != preview["confirmation"]:
        raise ReconstructionRequired(preview)
    from .analysis_support import require_analysis_backend
    require_analysis_backend(case)
    from .runner import project_root
    base=project_root()/'.cache/analysis-trajectories'
    base.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='single-',dir=base) as directory:
        reconstruction_case = case
        if getattr(case, 'kind', None) == 'ignition':
            reconstruction_case = replace(case, config={**case.config, '_full_ignition_history': True})
        rebuilt=simulate_case(reconstruction_case,directory,cancel_file)
        if rebuilt.status=='cancelled': raise Cancelled(rebuilt.reason)
        if rebuilt.status!='success': raise ValueError('Single-case trajectory reconstruction failed: '+rebuilt.reason)
        for key,value in result.predictions.items():
            actual=rebuilt.predictions.get(key)
            if actual is None or not np.isfinite(actual) or abs(actual-value)>max(abs(value)*case.config.get('validation_relative',.01),case.config.get('validation_absolute',1e-10)):
                raise ValueError('Reconstructed trajectory disagrees with the retained observable: '+key)
        yield replace(result,history_path=rebuilt.history_path)


def compute_rop(case,result,species,row,*args,**kwargs):
    from .analysis_support import require_analysis_backend
    confirmation = kwargs.pop("reconstruction_confirmation", None)
    preview = preview_reconstruction(case, result)
    if preview["requires_confirmation"] and confirmation != preview["confirmation"]:
        raise ReconstructionRequired(preview)
    require_analysis_backend(case)
    _,coordinates=analysis.history_coordinates(case,result)
    if not 0<=row<len(coordinates): raise ValueError('Selected history row is outside retained states')
    # The compact archive retains only its endpoints.  A diagnostic may still
    # request an arbitrary physical position; consume that request here and
    # map it to the nearest point of the reconstructed trajectory.
    requested=kwargs.pop('rop_coordinate',None)
    selected=float(case.config.get('analysis_coordinate', coordinates[row])) if requested is None else float(requested)
    if not np.isfinite(selected):
        raise ValueError('ROP coordinate must be finite')
    if (selected < float(coordinates[0]) or selected > float(coordinates[-1])) and 'analysis_coordinate' not in case.config:
        # Compact archives can have endpoint metadata only; validate against
        # the configured physical domain when it is available.
        end = (case.config.get('width') or case.config.get('burner_width')
               if case.kind in {'flame','burner_profile'} else case.config.get('time_end'))
        if end is None or selected < 0 or selected > float(end):
            raise ValueError('Selected ROP coordinate is outside the available domain')
    with full_trajectory(case, result, kwargs.get('cancel_file'), confirmation=confirmation) as rebuilt:
        _,full=analysis.history_coordinates(case,rebuilt)
        if selected < float(full[0]) or selected > float(full[-1]):
            raise ValueError('Selected ROP coordinate is outside the reconstructed trajectory')
        index=int(np.argmin(abs(full-selected)))
        output=analysis.compute_rop(case,rebuilt,species,index,*args,**kwargs)
        if isinstance(output,dict):
            output.setdefault('requested_coordinate', selected)
            output.setdefault('actual_coordinate', float(full[index]))
        return output


compute_sensitivity=analysis.compute_sensitivity


def compute_temperature_sensitivity(case,result,indices,reference_time,cancel_file=None,*args,**kwargs):
    confirmation = kwargs.pop("reconstruction_confirmation", None)
    with full_trajectory(case, result, cancel_file, confirmation=confirmation) as rebuilt:
        return analysis.compute_temperature_sensitivity(case,rebuilt,indices,reference_time,cancel_file,*args,**kwargs)
