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


@pytest.fixture
def browser_frames():
    yield file_integrity
    file_integrity.remember_browser_frames({})


def test_a_frame_the_browser_verified_while_saving_is_not_hashed_again(tmp_path, browser_frames):
    data = bytes(range(256)) * 4001
    path = tmp_path / 'frame.fits.fz'; path.write_bytes(data)
    link = tmp_path / 'link.fits.fz'; link.symlink_to(path)
    digest = hashlib.sha256(data).hexdigest()
    browser_frames.remember_browser_frames({str(path): [len(data), digest]})
    with patch.object(file_integrity.hashlib, 'file_digest', side_effect=AssertionError('reread a verified frame')):
        for opened in (path, link):
            with opened.open('rb') as stream:
                assert file_integrity.file_sha256(stream) == digest
                assert stream.tell() == len(data)
    # Any other file, a changed length or a partial read is hashed as before.
    other = tmp_path / 'other.fits.fz'; other.write_bytes(b'other')
    with other.open('rb') as stream:
        assert file_integrity.file_sha256(stream) == hashlib.sha256(b'other').hexdigest()
    with path.open('rb') as stream:
        stream.seek(10)
        assert file_integrity.file_sha256(stream) == hashlib.sha256(data[10:]).hexdigest()
    path.write_bytes(data + b'x')
    with path.open('rb') as stream:
        assert file_integrity.file_sha256(stream) == hashlib.sha256(data + b'x').hexdigest()


def test_browser_frame_registry_replaces_its_entries_and_ignores_malformed_ones(tmp_path, browser_frames):
    first, second = tmp_path / 'a', tmp_path / 'b'
    browser_frames.remember_browser_frames({str(first): [5, 'a' * 64], str(second): [0, 'b' * 64], 'c': [5, 'not hex']})
    assert set(file_integrity.browser_verified) == {str(first.resolve())}
    browser_frames.remember_browser_frames({str(second): [7, 'b' * 64]})
    assert set(file_integrity.browser_verified) == {str(second.resolve())}
    browser_frames.remember_browser_frames({})
    assert file_integrity.browser_verified == {}
