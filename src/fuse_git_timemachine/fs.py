"""Thin FUSE adapter around :class:`~fuse_git_timemachine.model.GitView`."""

from __future__ import annotations

import errno
import functools
import os
from typing import Any, Callable, Dict, List

from mfusepy import FuseOSError, Operations

from .model import GitFsError, GitView

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC


def _translate(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Turn GitFsError into the FuseOSError that libfuse understands."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except GitFsError as exc:
            raise FuseOSError(exc.errno) from None

    return wrapper


class GitTimeMachine(Operations):
    """Read-only filesystem. Every write-ish operation inherits EROFS from ``Operations``."""

    def __init__(self, view: GitView) -> None:
        self.view = view
        self._uid = os.getuid()
        self._gid = os.getgid()

    @_translate
    def getattr(self, path: str, fh: Any = None) -> Dict[str, Any]:
        a = self.view.getattr(path)
        return {
            "st_mode": a.mode,
            "st_nlink": a.nlink,
            "st_size": a.size,
            "st_atime": a.mtime,
            "st_mtime": a.mtime,
            "st_ctime": a.mtime,
            "st_uid": self._uid,
            "st_gid": self._gid,
        }

    @_translate
    def readdir(self, path: str, fh: Any) -> List[str]:
        return [".", ".."] + self.view.readdir(path)

    @_translate
    def readlink(self, path: str) -> str:
        return self.view.readlink(path)

    @_translate
    def open(self, path: str, flags: int) -> int:
        if flags & _WRITE_FLAGS:
            raise FuseOSError(errno.EROFS)
        self.view.read(path, 0, 0)  # existence + "is it a file?" check
        return 0

    @_translate
    def read(self, path: str, size: int, offset: int, fh: Any) -> bytes:
        return self.view.read(path, size, offset)

    @_translate
    def access(self, path: str, amode: int) -> int:
        self.view.getattr(path)
        if amode & os.W_OK:
            raise FuseOSError(errno.EROFS)
        return 0

    def statfs(self, path: str) -> Dict[str, int]:
        return {
            "f_bsize": 4096,
            "f_frsize": 4096,
            "f_blocks": 0,
            "f_bfree": 0,
            "f_bavail": 0,
            "f_files": 0,
            "f_ffree": 0,
            "f_favail": 0,
            "f_namemax": 255,
        }
