import hashlib
import io
from unittest.mock import patch
import pytest
from app import file_integrity


def test_browser_and_native_fallback_hash_exact_remaining_bytes(tmp_path):
    data = bytes(range(256)) * 10001
    path = tmp_path / 'frame.fits'
    path.write_bytes(data)
    for offset in (0, 8193, len(data)):
        with path.open('rb') as stream:
            stream.seek(offset)
            assert file_integrity.file_sha256(stream) == hashlib.sha256(data[offset:]).hexdigest()
            assert stream.tell() == len(data)
    assert file_integrity.file_sha256(io.BytesIO(data)) == hashlib.sha256(data).hexdigest()


def test_host_failure_does_not_skip_verification(tmp_path):
    path = tmp_path / 'frame.fits'; path.write_bytes(b'input')
    with path.open('rb') as stream, patch.object(file_integrity, 'host_sha256', return_value='bad'):
        with pytest.raises(ValueError, match='invalid input checksum'):
            file_integrity.file_sha256(stream)
    with path.open('rb') as stream, patch.object(file_integrity, 'host_sha256', side_effect=OSError('changed')):
        with pytest.raises(OSError, match='changed'):
            file_integrity.file_sha256(stream)
    with path.open('rb') as stream, patch.object(file_integrity, 'host_sha256', return_value=None):
        assert file_integrity.file_sha256(stream) == hashlib.sha256(b'input').hexdigest()
