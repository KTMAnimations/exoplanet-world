import hashlib
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

from app.file_integrity_receipts import VerifiedInputs


def seeded(tmp_path):
    image = tmp_path / 'original.fits'
    image.write_bytes(bytes(range(256)) * 9000)
    receipts = VerifiedInputs(tmp_path)
    with image.open('rb') as stream:
        expected = receipts.digest(stream)
    receipts.flush()
    return image, expected


@pytest.mark.parametrize('additional_frames', [0, 5000])
def test_native_receipts_are_reused_by_a_fresh_node_interpreter(tmp_path, additional_frames):
    image, expected = seeded(tmp_path)
    cache = VerifiedInputs(tmp_path)
    for index in range(additional_frames):
        cache.remember(f'0:{index}:100:1:1:0', expected)
    cache.flush()
    assert len(VerifiedInputs(tmp_path).entries) == additional_frames + 1
    module = Path(__file__).resolve().parents[1] / 'app/file_integrity.mjs'
    source = '''
import fs from 'node:fs';
import {syncBuiltinESMExports} from 'node:module';
import {configureFileIntegrityCache,fileSha256} from MODULE;
const [root,image,expected] = process.argv.slice(1);
const NODEFS={}, FS={filesystems:{NODEFS},getStream:nfd=>({nfd,node:{mount:{type:NODEFS}}})};
configureFileIntegrityCache(FS,root+'/preview-calibration/verified-inputs.json');
fs.readSync=()=>{throw Error('Unchanged original was reread');};syncBuiltinESMExports();
const fd=fs.openSync(image,'r');
if(fileSha256(FS,fd,0)!==expected)throw Error('Checksum differs');
fs.closeSync(fd);
'''.replace('MODULE', json.dumps(module.as_uri()))
    subprocess.run(['node', '--input-type=module', '-e', source, str(tmp_path), str(image), expected],
                   check=True, capture_output=True, text=True, timeout=30)


def test_fresh_native_reader_reuses_receipts_and_preserves_the_offset(tmp_path):
    image, expected = seeded(tmp_path)
    cache = VerifiedInputs(tmp_path)
    with image.open('rb') as stream, patch('app.file_integrity_receipts.file_sha256', side_effect=AssertionError('reread')):
        assert cache.digest(stream) == expected
        assert stream.tell() == image.stat().st_size
    with image.open('rb') as stream:
        stream.seek(173)
        assert cache.digest(stream) == hashlib.sha256(image.read_bytes()[173:]).hexdigest()


def test_calibration_reuses_the_imported_originals_verified_digest(tmp_path):
    from app.calibration import CalibrationSession
    dataset = tmp_path / 'dataset'
    dataset.mkdir()
    image = dataset / 'original.bin'
    image.write_bytes(bytes(range(256)) * 9000)
    verified = VerifiedInputs(tmp_path)
    with image.open('rb') as stream:
        expected = verified.digest(stream)
    verified.flush()
    with patch('app.file_integrity_receipts.file_sha256', side_effect=AssertionError('Verified original was reread')):
        assert CalibrationSession(dataset).digest(image) == expected


def test_calibration_rehashes_a_changed_original_despite_a_saved_receipt(tmp_path):
    from app.calibration import CalibrationSession
    dataset = tmp_path / 'dataset'
    dataset.mkdir()
    image = dataset / 'original.bin'
    image.write_bytes(b'original')
    verified = VerifiedInputs(tmp_path)
    with image.open('rb') as stream:
        previous = verified.digest(stream)
    verified.flush()
    before = image.stat()
    image.write_bytes(b'modified')
    os.utime(image, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert CalibrationSession(dataset).digest(image) == hashlib.sha256(b'modified').hexdigest() != previous


@pytest.mark.parametrize('change', ['truncated', 'checksum', 'symlink'])
def test_invalid_receipts_require_full_verification(tmp_path, change):
    image, expected = seeded(tmp_path)
    saved = tmp_path / 'preview-calibration/verified-inputs.json'
    if change == 'truncated':
        saved.write_text('{')
    elif change == 'checksum':
        value = json.loads(saved.read_text())
        value['entries'][0][1] = '0' * 64
        saved.write_text(json.dumps(value))
    else:
        outside = tmp_path / 'elsewhere.json'
        saved.replace(outside)
        saved.symlink_to(outside)
    cache = VerifiedInputs(tmp_path)
    assert not cache.entries
    with image.open('rb') as stream:
        assert cache.digest(stream) == expected


def test_mutation_during_a_read_never_creates_a_receipt(tmp_path):
    image = tmp_path / 'original.fits'; image.write_bytes(b'original')
    cache = VerifiedInputs(tmp_path)
    def changed(source):
        result = hashlib.sha256(source.read()).hexdigest()
        image.write_bytes(b'modified')
        return result
    with image.open('rb') as stream, patch('app.file_integrity_receipts.file_sha256', side_effect=changed):
        with pytest.raises(ValueError, match='changed during'):
            cache.digest(stream)
    assert not cache.entries


def test_optional_cache_write_failure_does_not_fail_verification(tmp_path):
    image = tmp_path / 'original.fits'; image.write_bytes(b'original')
    (tmp_path / 'preview-calibration').write_bytes(b'occupied')
    cache = VerifiedInputs(tmp_path)
    with image.open('rb') as stream:
        assert cache.digest(stream) == hashlib.sha256(b'original').hexdigest()
    cache.flush()
    assert not cache.enabled


def test_replacing_a_path_cannot_reuse_the_preceding_files_receipt(tmp_path):
    image, expected = seeded(tmp_path)
    original = image.open('rb')
    before = os.fstat(original.fileno())
    replacement = tmp_path / 'replacement.fits'
    replacement.write_bytes(b'x' * before.st_size)
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    replacement.replace(image)
    cache = VerifiedInputs(tmp_path)
    with original:
        assert cache.digest(original) == expected
    with image.open('rb') as stream:
        assert cache.digest(stream) != expected
