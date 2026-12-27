"""Bind a native preview and the referenced Chemkin build to T06 identities."""

from copy import deepcopy
from pathlib import Path

from ...models import file_hash
from .capabilities import model_files


_ADAPTER_FILES = ('__init__.py', 'capabilities.py', 'discovery.py', 'environment.py',
                  'identity.py', 'inputs.py', 'templates.py', 'parse.py', 'process.py', 'protocol.py')
_RUNTIME_KEYS = ('build_id', 'components', 'template_sha256')
_CLOSED_LIBRARIES = ('run_chemkin_env_setup_part2.bat', 'auroradll.dll', 'chemdll.dll',
                     'KINeticsdll.dll', 'xerces-c_3_2.dll')


def preview_identity(report, preview):
    """Return (_backend_runtime, scientific_identity) from matching T12a receipts."""
    model = preview.get('model')
    version = report.get('actual_version')
    if (report.get('code') != 'ok' or report.get('backend') != 'chemkin_cli'
            or preview.get('code') != 'ok' or version is None or version != preview.get('version')
            or not report.get('capabilities', {}).get(model, {}).get('files_present')):
        raise ValueError('Chemkin CLI discovery and preview must match')
    components = report['components']
    names = (*model_files(model), *_CLOSED_LIBRARIES)
    runtime = {'chemkin_version': version, 'build_id': report['build_id'],
               'components': {name: components[name]['sha256'] for name in names
                              if components[name]['present']},
               'template_sha256': preview['template_sha256']}
    scientific = {'model': model, 'phase': preview['phase'], 'species_map': deepcopy(preview['species_map']),
                  'inputs': {name: record['sha256'] for name, record in preview['files'].items()},
                  'fields': deepcopy(preview['fields'])}
    return runtime, scientific


def cli_fingerprint(runtime):
    source = Path(__file__).parent
    adapter = {name: file_hash(source / name) for name in _ADAPTER_FILES}
    adapter['config.py'] = file_hash(source.parent / 'config.py')
    return {'backend': 'chemkin_cli', 'versions': {'chemkin_version': runtime.get('chemkin_version')},
            'adapter': adapter, 'runtime': {key: deepcopy(runtime.get(key)) for key in _RUNTIME_KEYS}}

