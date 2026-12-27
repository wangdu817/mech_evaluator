"""Explicit diagnostic capability boundary; no native backend imports."""

UNSUPPORTED_CHEMKIN_ANALYSIS = "不支持的分析后端"

def analysis_backend(case):
    config = case.get("config", {}) if isinstance(case, dict) else case.config
    return config.get("backend", "cantera")

def require_analysis_backend(case):
    if analysis_backend(case) not in {'cantera', 'chemkin'}:
        raise ValueError(UNSUPPORTED_CHEMKIN_ANALYSIS)


def require_cantera_analysis(case):
    if analysis_backend(case) != 'cantera':
        raise ValueError('Cantera-specific analysis cannot compute a Chemkin case')
