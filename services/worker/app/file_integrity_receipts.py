"""Private POSIX checksum receipts shared by the importer and Node science host.

Only verified reads or importer-owned writes may create entries. A receipt is
usable while descriptor identity, length, and nanosecond change times match.
Uploaded provenance never authorizes a receipt. Cache errors require ordinary
byte verification and cannot make an observation fail on their own.
"""
from collections import OrderedDict
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from .file_integrity import file_sha256

# Match the Node host: keep complete 10,000-frame nights and derived identities.
MAX_ENTRIES = 32768
MAX_BYTES = 16 * 1024**2


def identity(stat, offset=0):
    return ':'.join(map(str, (stat.st_dev, stat.st_ino, stat.st_size,
                             stat.st_mtime_ns, stat.st_ctime_ns, offset)))


def encoded_entries(entries):
    return json.dumps(entries, separators=(',', ':')).encode('ascii')


class VerifiedInputs:
    def __init__(self, root):
        self.path = Path(root) / 'preview-calibration' / 'verified-inputs.json'
        self.enabled = sys.platform not in {'emscripten', 'win32'}
        self.entries = OrderedDict()
        self.pending = 0
        if not self.enabled:
            return
        descriptor = None
        try:
            if self.path.parent.is_symlink():
                raise ValueError('Invalid receipt directory')
            descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
                raise ValueError('Invalid receipt file')
            with os.fdopen(descriptor, 'rb') as source:
                descriptor = None
                saved = json.load(source)
            entries = saved['entries']
            if (saved['version'] != 1 or not isinstance(entries, list) or len(entries) > MAX_ENTRIES
                    or hashlib.sha256(encoded_entries(entries)).hexdigest() != saved['checksum']
                    or any(not isinstance(entry, list) or len(entry) != 2
                           or not isinstance(entry[0], str) or len(entry[0]) > 200
                           or re.fullmatch(r'-?\d+(?::-?\d+){5}', entry[0]) is None
                           or not isinstance(entry[1], str) or re.fullmatch('[a-f0-9]{64}', entry[1]) is None
                           for entry in entries)):
                raise ValueError('Invalid receipt contents')
            self.entries.update(entries)
        except (OSError, ValueError, KeyError, TypeError, UnicodeError):
            pass
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def remember(self, key, checksum):
        if not self.enabled:
            return
        if key in self.entries:
            self.entries.move_to_end(key)
        if self.entries.get(key) != checksum:
            self.entries[key] = checksum
            self.pending += 1
        while len(self.entries) > MAX_ENTRIES:
            self.entries.popitem(last=False)

    def digest(self, source):
        if not self.enabled:
            return file_sha256(source)
        before = os.fstat(source.fileno())
        offset = source.tell()
        key = identity(before, offset)
        if not stat.S_ISREG(before.st_mode):
            return file_sha256(source)
        checksum = self.entries.get(key)
        if checksum is None:
            checksum = file_sha256(source)
        else:
            source.seek(0, 2)
        if identity(os.fstat(source.fileno()), offset) != key:
            raise ValueError('The observation file changed during its integrity check. Retry the import.')
        self.remember(key, checksum)
        if self.pending >= 20:
            self.flush()
        return checksum

    def flush(self):
        if not self.enabled or not self.pending:
            return
        temporary = None
        try:
            self.path.parent.mkdir(exist_ok=True)
            if self.path.parent.is_symlink():
                raise OSError('Invalid receipt directory')
            entries = [list(entry) for entry in self.entries.items()]
            payload = {'version': 1, 'entries': entries,
                       'checksum': hashlib.sha256(encoded_entries(entries)).hexdigest()}
            with tempfile.NamedTemporaryFile(mode='w', encoding='ascii', prefix='verified-inputs-',
                                             suffix='.partial', dir=self.path.parent, delete=False) as output:
                temporary = Path(output.name)
                os.chmod(temporary, 0o600)
                json.dump(payload, output, separators=(',', ':'))
            temporary.replace(self.path)
            self.pending = 0
        except OSError:
            self.enabled = False
            logging.getLogger(__name__).warning('Checksum receipts could not be saved; unchanged files may be checked again.')
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
