"""Storage-only adapters for the pinned WASM32 Python's 32-bit file seek API."""
import io
import os
import zipfile

_wide_file = None


def open_source(path):
    """Read originals in bounded chunks, including archives above 2 GiB."""
    return io.BufferedReader(_wide_file(path), buffer_size=1024**2) if _wide_file else open(path, 'rb')


def install_large_zip_reader(read, stat):
    """Keep zipfile's CRC/decompression logic; only transport wide file offsets.

    An individual image still has the existing working-memory guard. A ZIP of
    many small images may exceed 2 GiB, which this Python build cannot seek
    through using FileIO. JavaScript FS offsets are exact up to 2**53-1.
    """
    global _wide_file
    if _wide_file is not None:
        return _wide_file
    original = zipfile.ZipFile

    class WideFile(io.RawIOBase):
        def __init__(self, path):
            super().__init__()
            self.path = os.fspath(path)
            self.name = self.path
            self.size = int(stat(self.path))
            self.position = 0

        def readable(self):
            return True

        def seekable(self):
            return True

        def tell(self):
            self._checkClosed()
            return self.position

        def seek(self, offset, whence=0):
            self._checkClosed()
            if whence not in (0, 1, 2):
                raise ValueError("Invalid seek mode")
            position = int(offset) + (self.position if whence == 1 else self.size if whence == 2 else 0)
            if not 0 <= position <= 2**53 - 1:
                raise ValueError("Invalid local file position")
            self.position = position
            return position

        def readinto(self, buffer):
            self._checkClosed()
            count = min(len(buffer), 1024**2, max(0, self.size - self.position))
            if not count:
                return 0
            data = read(self.path, self.position, count)
            try:
                value = data.to_py() if hasattr(data, 'to_py') else data
                if len(value) != count:
                    raise OSError("The browser could not read the complete original file")
                buffer[:count] = value
            finally:
                if hasattr(data, 'destroy'):
                    data.destroy()
            self.position += count
            return count

    class LocalZipFile(original):
        def __init__(self, file, mode='r', *args, **kwargs):
            owned = None
            if mode == 'r' and isinstance(file, (str, os.PathLike)) and int(stat(os.fspath(file))) > 2**31 - 1:
                owned = io.BufferedReader(WideFile(file), buffer_size=1024**2)
                file = owned
            try:
                super().__init__(file, mode, *args, **kwargs)
                if owned is not None:
                    self._filePassed = 0  # ZipFile owns and closes this adapter.
            except BaseException:
                if owned is not None:
                    owned.close()
                raise

    zipfile.ZipFile = LocalZipFile
    _wide_file = WideFile
    return WideFile


def install_pyodide_files():
    """Use the same large-file transport with NodeFS, OPFS and WORKERFS."""
    import js
    from pyodide_js import FS

    def read(path, position, length):
        stream = FS.open(path, 'r')
        try:
            buffer = js.Uint8Array.new(length)
            count = FS.read(stream, buffer, 0, length, position)
            return buffer.subarray(0, count)
        finally:
            FS.close(stream)

    return install_large_zip_reader(read, lambda path: FS.stat(path).size)
