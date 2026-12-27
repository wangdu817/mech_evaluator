"""Preserve native gas inputs and render isolated, read-only-source previews."""

from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from shutil import rmtree
import os
import stat
from tempfile import mkdtemp

from ...workspace_identity import scratch_preflight
from .templates import InvalidPreview, check_parameters, render_closed_batch, species_token


_BLOCK = 1024 * 1024
_PREVIEW_PATH = 'ckp-12345678/reactor.inp'


def _native_stream(stack, source, name):
    try:
        path = Path(source)
        if name == 'chem.inp' and path.suffix.lower() != '.inp':
            raise InvalidPreview('native_inp_required')
        # Check before open to avoid reading special files. Check the open handle too.
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise InvalidPreview(f'invalid_native_file: {name}')
        stream = stack.enter_context(path.open('rb'))
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
            raise InvalidPreview(f'invalid_native_file: {name}')
        return stream, info
    except (OSError, ValueError, TypeError) as error:
        if isinstance(error, InvalidPreview):
            raise
        raise InvalidPreview(f'unreadable_native_file: {name}') from None


def _native_species(stream):
    """Read the gas SPECIES block without interpreting thermo or reaction text."""
    active = False
    names = {}
    for line in stream:
        tokens = line.partition(b'!')[0].split()
        if not tokens:
            continue
        if not active:
            if tokens[0].upper() not in (b'SPEC', b'SPECIES'):
                continue
            active = True
            tokens = tokens[1:]
        for token in tokens:
            if token.upper() == b'END':
                if names:
                    stream.seek(0)
                    return names
                raise InvalidPreview('empty_native_species_block')
            name = token.decode('ascii', errors='replace')
            normalized = name.casefold()
            if normalized in names and name != names[normalized]:
                raise InvalidPreview('ambiguous_native_species')
            names[normalized] = name
    raise InvalidPreview('native_species_block_missing_or_unterminated')


def _copy_native(stream, info, destination):
    checksum = sha256()
    size = 0
    with destination.open('xb') as output:
        for block in iter(lambda: stream.read(_BLOCK), b''):
            checksum.update(block)
            output.write(block)
            size += len(block)
    current = os.fstat(stream.fileno())
    if (size, current.st_size, current.st_mtime_ns) != (info.st_size, info.st_size, info.st_mtime_ns):
        raise InvalidPreview('native_input_changed_during_preview')
    return {'sha256': checksum.hexdigest(), 'size_bytes': size, 'source': 'native_original_bytes'}


def _scratch_root(scratch_root, protected_roots, streams):
    if scratch_root is None:
        raise InvalidPreview('dedicated_scratch_root_required')
    try:
        root = Path(scratch_root).absolute()
        if str(root).startswith('\\\\') or not str(root).isascii() or len(str(root)) > 64:
            raise InvalidPreview('scratch_root_must_be_short_local_ascii')
        roots = [Path(path).resolve(strict=False) for path in protected_roots]
        resolved = root.resolve(strict=True)
        if root != resolved or any(resolved.is_relative_to(path) for path in roots):
            raise InvalidPreview('scratch_root_overlaps_protected_root')
        if any((parent / '.pyteck').is_dir() for parent in (resolved, *resolved.parents)):
            raise InvalidPreview('scratch_root_inside_active_workspace')
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        if isinstance(error, InvalidPreview):
            raise
        raise InvalidPreview('invalid_scratch_root') from None

    footprint = sum(info.st_size for _, info in streams.values())
    admission = scratch_preflight(root, internal_path=_PREVIEW_PATH, required_bytes=footprint)
    if not admission['can_compute']:
        raise InvalidPreview('scratch_preflight: ' + admission['reason']['code'])
    return root


def preview_chemkin_cli_inputs(*, model, version, mechanism, thermo, parameters,
                               scratch_root, transport=None, phase='gas', species_map=None,
                               protected_roots=()):
    """Preview v252 native inputs under a caller-selected, private T07 scratch root.

    The receipt uses fixed relative paths. The caller owns the preview ID's directory
    and can remove it after viewing. A caller with active output roots passes them
    through protected_roots. No processes are started.
    """
    if model not in ('ignition', 'profile') or version != '252':
        return {'code': 'unsupported_model', 'reason': 'template_unavailable_for_model_and_version'}
    directory = None
    try:
        if not species_token(phase):
            raise InvalidPreview('invalid_gas_phase_label')
        check_parameters(parameters)
        mapping = {} if species_map is None else species_map
        with ExitStack() as stack:
            streams = {'chem.inp': _native_stream(stack, mechanism, 'chem.inp'),
                       'therm.dat': _native_stream(stack, thermo, 'therm.dat')}
            if transport is not None:
                streams['tran.dat'] = _native_stream(stack, transport, 'tran.dat')
            rendered = render_closed_batch(parameters, _native_species(streams['chem.inp'][0]), mapping)
            content = rendered['text'].encode('ascii')
            root = _scratch_root(scratch_root, protected_roots, streams)
            directory = Path(mkdtemp(prefix='ckp-', dir=root))
            files = {name: _copy_native(stream, info, directory / name)
                     for name, (stream, info) in streams.items()}
            with (directory / 'reactor.inp').open('xb') as output:
                output.write(content)
            files['reactor.inp'] = {'sha256': sha256(content).hexdigest(), 'size_bytes': len(content),
                                    'source': 'v252_closed_batch_template'}
    except (InvalidPreview, OSError) as error:
        if directory is not None:
            try:
                rmtree(directory)
            except OSError:
                return {'code': 'input_invalid', 'reason': 'preview_cleanup_failed',
                        'cleanup_id': directory.name}
        return {'code': 'input_invalid',
                'reason': str(error) if isinstance(error, InvalidPreview) else 'preview_io_failed'}
    return {'code': 'ok', 'model': model, 'version': version, 'phase': phase,
            'species_map': dict(mapping), 'preview_id': directory.name, 'files': files,
            'text_summary': {'lines': len(content.splitlines()), **files['reactor.inp']}, **rendered}

