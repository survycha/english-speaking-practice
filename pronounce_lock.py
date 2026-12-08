"""Open coordination files without showing them in a normal Explorer listing."""

from contextlib import contextmanager, suppress
from ctypes import windll
from stat import FILE_ATTRIBUTE_HIDDEN, FILE_ATTRIBUTE_NORMAL


@contextmanager
def open_hidden_lock(path):
    with path.open("a+b") as lock:
        # Failure to set a display attribute must not affect coordination.
        with suppress(OSError):
            attributes = path.stat().st_file_attributes
            if not attributes & FILE_ATTRIBUTE_HIDDEN:
                attributes = (attributes & ~FILE_ATTRIBUTE_NORMAL) | FILE_ATTRIBUTE_HIDDEN
                windll.kernel32.SetFileAttributesW(str(path), attributes)
        yield lock
