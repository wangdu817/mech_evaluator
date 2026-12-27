"""Same-directory atomic JSON publication with independent staging files."""
import json
import math
import os
from pathlib import Path
import tempfile
import time


def replace_file(source, destination):
    """Publish a closed temporary file through transient Windows sharing locks."""
    for attempt in range(8):
        try:
            return source.replace(destination)
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(min(.05 * 2**attempt, .5))


def _finite_json(item):
    if isinstance(item, float) and not math.isfinite(item):
        return None
    if isinstance(item, dict):
        return {key: _finite_json(value) for key, value in item.items()}
    if isinstance(item, (tuple, list)):
        return [_finite_json(value) for value in item]
    return item


def atomic_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, filename = tempfile.mkstemp(prefix=".write-", suffix=".tmp", dir=path.parent)
    temporary = Path(filename)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        replace_file(temporary, path)
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_json(path, data):
    text = json.dumps(_finite_json(data), ensure_ascii=False, indent=2, allow_nan=False)
    atomic_bytes(path, text.replace("\n", os.linesep).encode("utf-8"))