"""Inspect static Windows Chemkin declarations without executing scripts."""

from hashlib import sha256
from pathlib import Path
import re
import stat

from ...models import file_hash


_DECLARATION = re.compile(
    r'^\s*@?(?:set\s+"?CHEMKIN_VERS(?:ION)?\s*=\s*|(?:rem|::)\s+Chemkin\s+version\s*[:=]?\s*)'
    r'(?:[vV])?(?P<major>[0-9]{2})(?:\.)?(?P<release>[0-9])(?:\.[0-9]{1,4})?\s*"?\s*$',
    re.IGNORECASE | re.MULTILINE,
)


def inspect_components(root, home, components):
    """Only report fixed relative names, presence, and content fingerprints."""
    result = {}
    paths = {}
    for name, relative in components.items():
        path = home / relative
        record = {'relative_path': relative, 'present': False, 'sha256': None}
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root) or not resolved.is_relative_to(home):
                record['reason'] = 'outside_installation'
            elif resolved != path:
                record['reason'] = 'component_alias'
            else:
                info = resolved.stat()
                if not stat.S_ISREG(info.st_mode) or not info.st_size:
                    record['reason'] = 'not_nonempty_regular_file'
                else:
                    record.update(present=True, sha256=file_hash(resolved))
                    paths[name] = resolved
        except FileNotFoundError:
            record['reason'] = 'missing'
        except (OSError, RuntimeError, ValueError):
            record['reason'] = 'unreadable'
        result[name] = record
    return result, paths


def script_versions(script: Path | None, expected_sha256):
    """Extract only allowlisted version declarations and discard all script values."""
    if script is None:
        return [], 'setup_script_missing'
    try:
        with script.open('rb') as stream:
            content = stream.read(256 * 1024 + 1)
        if len(content) > 256 * 1024 or sha256(content).hexdigest() != expected_sha256:
            return [], 'setup_declaration_unreadable'
        text = content.decode('utf-8-sig', errors='replace').replace('\r\n', '\n')
    except OSError:
        return [], 'setup_declaration_unreadable'
    releases = {match['major'] + match['release'] for match in _DECLARATION.finditer(text)}
    return sorted(releases), None if releases else 'setup_version_undeclared'

