"""Load Cantera mechanisms on Windows with Unicode project directories."""
from pathlib import Path
import os
import re
import tempfile
import cantera as ct
import yaml


def _input_file(path, parent=None):
    source = Path(path).expanduser()
    locations = [Path(parent)] if parent else []
    locations.extend(Path(p) for p in ct.get_data_directories())
    for candidate in [source, *(base / source for base in locations)]:
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError(f"Mechanism file does not exist: {path}")


def _stage_yaml(source, directory, copied):
    if source in copied:
        return copied[source]
    target = directory / f"input-{len(copied)}.yaml"
    copied[source] = target
    text = source.read_text(encoding="utf-8-sig")
    data = yaml.load(text, Loader=yaml.BaseLoader)

    def references(value):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from references(key)
                yield from references(item)
        elif isinstance(value, list):
            for item in value:
                yield from references(item)
        elif isinstance(value, str) and re.fullmatch(r'.+\.ya?ml/[^/\s]+', value):
            yield value

    for reference in set(references(data)):
        filename, section = reference.rsplit('/', 1)
        dependency = _input_file(filename, source.parent)
        staged = _stage_yaml(dependency, directory, copied)
        text = text.replace(reference, f"{staged.name}/{section}")
    target.write_text(text, encoding="utf-8")
    return target


def load_gas(path, phase=""):
    source = _input_file(path)
    # An ASCII relative path still resolves through the current directory.
    # Cantera's Windows file I/O cannot do that when cwd contains Unicode.
    # Absolute paths also retain the base directory for external YAML imports.
    if str(source).isascii():
        return ct.Solution(str(source), phase) if phase else ct.Solution(str(source))
    temporary_root = Path(tempfile.gettempdir())
    if not str(temporary_root).isascii():
        temporary_root = Path(os.environ.get('LOCALAPPDATA', str(temporary_root))) / 'Temp'
    if not str(temporary_root).isascii():
        raise ValueError('Cantera mechanism imports require an ASCII temporary directory')
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='pyteck-yaml-', dir=temporary_root) as directory:
        staged = _stage_yaml(source, Path(directory), {})
        return ct.Solution(str(staged), phase) if phase else ct.Solution(str(staged))
