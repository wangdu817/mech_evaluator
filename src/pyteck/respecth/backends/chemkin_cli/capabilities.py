"""Model-specific file requirements and conservative qualification state."""

MODEL_PROGRAMS = {
    'ignition': 'CKReactorGenericClosed.exe',
    'profile': 'CKReactorGenericClosed.exe',
    'pfr': 'CKReactorGenericClosed.exe',
    'jsr': 'CKReactorGenericPSR.exe',
    'flame': 'CKReactorFreelyPropagatingFlame.exe',
    'burner_profile': 'CKReactorBurnerStabilizedFlame.exe',
}
COMMON_FILES = ('run_chemkin_env_setup.bat', 'chemkindata.dtd', 'chem.exe', 'GetSolution.exe')
REQUIRED_FILES = (*COMMON_FILES, 'tran.exe', *dict.fromkeys(MODEL_PROGRAMS.values()))


def model_files(model):
    transport = ('tran.exe',) if model in ('flame', 'burner_profile') else ()
    return (*COMMON_FILES, MODEL_PROGRAMS[model], *transport)


def capability_matrix(components, version_status=None):
    result = {}
    for model, executable in MODEL_PROGRAMS.items():
        missing = [name for name in model_files(model) if not components.get(name, {}).get('present')]
        reasons = ['environment_not_initialized', 't14_qualification_missing']
        if missing:
            reasons.insert(0, 'components_missing')
        if version_status:
            reasons.insert(0, version_status)
        if model not in ('ignition', 'profile'):
            reasons.append('input_preview_unavailable')
        result[model] = {
            'executable': executable,
            'files_present': not missing,
            'env_ready': False,
            'license_status': 'unknown',
            'qualified': False,
            'production_enabled': False,
            'missing': missing,
            'reasons': reasons,
        }
    return result

