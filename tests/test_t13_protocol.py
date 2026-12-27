from pathlib import Path

import pytest


def test_content_failure_with_zero_exit():
    from pyteck.respecth.backends.chemkin_cli.process import failure_code
    assert failure_code('solve', 0, 'THE SPECIFIED END TIME HAS BEEN REACHED\nTASK INTERRUPTED') == 'not_converged'
    assert failure_code('preprocess', 0, 'ERROR: no valid chemistry') == 'preprocess_failed'
    assert failure_code('export', 0, 'License checkout failed') == 'license_error'


def test_fresh_output_required(tmp_path):
    from pyteck.respecth.backends.chemkin_cli.process import ProtocolError, expect_absent

    (tmp_path / 'CKSoln.ckcsv').write_text('old')
    with pytest.raises(ProtocolError, match='stale_output'):
        expect_absent(tmp_path, ('CKSoln.ckcsv',))


def test_slot_and_task_staging_are_outside_long_unicode_workspace(tmp_path_factory):
    from pyteck.respecth.runner import _stage_slot_history, _slot_scratch
    from pyteck.respecth.models import CaseResult
    base = tmp_path_factory.getbasetemp()
    output = base / ('长工作区' * 18)
    work = output / 'work'
    work.mkdir(parents=True)
    with _slot_scratch(output) as scratch:
        attempt = Path(scratch) / 'task'
        attempt.mkdir()
        source = attempt / 'history.h5'
        source.write_bytes(b'original bytes')
        result = CaseResult('case', 'success', history_path=str(source), metadata={'identity': 1})
        copied = _stage_slot_history(result, attempt, work)
        assert source.read_bytes() == Path(copied.history_path).read_bytes()
        assert Path(copied.history_path).parent == work
        assert copied.metadata == result.metadata
        assert str(attempt).isascii() and not attempt.is_relative_to(output)
    assert not Path(scratch).exists()

