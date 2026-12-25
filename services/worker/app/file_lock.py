"""exclusive cache file locks"""
from contextlib import contextmanager
import errno
import os
import sys
import time


@contextmanager
def exclusive_file_lock(path):
    if sys.platform == "emscripten":
        #browser observation owned by one worker
        yield
        return
    with open(path, "a+b") as handle:
        if os.name == "nt":
            import msvcrt
            #always lock byte zero for windows
            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno != errno.EACCES:
                        raise
                    time.sleep(.05)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
