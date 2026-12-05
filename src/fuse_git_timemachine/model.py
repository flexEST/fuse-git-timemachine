"""The virtual tree, independent of FUSE.

``GitView`` answers the questions a filesystem asks (``getattr``, ``readdir``,
``read``, ``readlink``) about a virtual layout built on top of a Git repository::

    /
    ├── HEAD/                 tree of the currently checked-out commit
    ├── branches/<name>/      one directory per local branch (nested for feature/x)
    ├── remotes/<remote>/<name>/
    ├── tags/<name>/          lightweight and annotated tags (peeled to commits)
    └── commits/<hash>/       every commit; any unique hash prefix (>= 4 chars) resolves

Nothing is ever checked out: file contents are read straight from the object
database on demand. Keeping this layer free of FUSE makes it unit-testable.
"""

from __future__ import annotations

import errno
import os
import stat
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple, Union

import pygit2
from pygit2.enums import SortMode

TOP_COMMITS = "commits"
TOP_BRANCHES = "branches"
TOP_TAGS = "tags"
TOP_REMOTES = "remotes"
TOP_HEAD = "HEAD"

# Git tree entry modes.
MODE_TREE = 0o040000
MODE_LINK = 0o120000
MODE_GITLINK = 0o160000  # submodule
MODE_EXEC = 0o100755

_HEX = frozenset("0123456789abcdef")


class GitFsError(Exception):
    """Raised for any condition that maps onto a POSIX errno."""

    def __init__(self, err: int, detail: str = "") -> None:
        super().__init__(f"{errno.errorcode.get(err, err)}: {detail}" if detail else str(err))
        self.errno = err


@dataclass(frozen=True)
class Attr:
    mode: int  # full st_mode, including the file type bits
    size: int
    mtime: int
    nlink: int


@dataclass
class Options:
    #: Max entries listed in ``commits/`` (0 = unlimited). Lookups by hash always work.
    max_commits: int = 10_000
    #: Seconds between re-reading refs, so new commits/branches show up while mounted.
    refresh: float = 2.0
    #: Upper bound for the in-memory blob cache, in bytes.
    cache_bytes: int = 64 * 1024 * 1024


@dataclass(frozen=True)
class _VDir:
    """A synthetic directory (root, commits/, branches/, a ref-prefix dir...)."""

    listing: Callable[[], List[str]]


@dataclass(frozen=True)
class _GitNode:
    oid: str  # id of the tree / blob / gitlink this path points at
    mode: int  # git filemode
    mtime: int


_Node = Union[_VDir, _GitNode]


class _RefTable:
    """Refs of one kind, with nested names (``feature/x``) exposed as directories."""

    def __init__(self, refs: Dict[str, str]) -> None:
        self.refs = refs
        self._dirs: Dict[str, set] = {}
        for name in refs:
            parts = name.split("/")
            for i in range(len(parts)):
                self._dirs.setdefault("/".join(parts[:i]), set()).add(parts[i])

    def __bool__(self) -> bool:
        return bool(self.refs)

    def children(self, prefix: str) -> List[str]:
        return sorted(self._dirs.get(prefix, ()))

    def lookup(self, parts: List[str]) -> Optional[Tuple[str, str, List[str]]]:
        """Return ("dir", prefix, []) or ("ref", commit, remaining_path) or None."""
        if not parts:
            return ("dir", "", [])
        name = ""
        for i, part in enumerate(parts):
            name = f"{name}/{part}" if name else part
            if name in self.refs:
                return ("ref", self.refs[name], parts[i + 1 :])
            if name not in self._dirs:
                return None
        return ("dir", name, [])


class _LRU:
    """Tiny LRU keyed cache with an entry budget."""

    def __init__(self, maxsize: int) -> None:
        self.maxsize = maxsize
        self._d: "OrderedDict[str, object]" = OrderedDict()

    def get(self, key: str):
        try:
            self._d.move_to_end(key)
            return self._d[key]
        except KeyError:
            return None

    def put(self, key: str, value: object) -> None:
        self._d[key] = value
        self._d.move_to_end(key)
        while len(self._d) > self.maxsize:
            self._d.popitem(last=False)


class GitView:
    def __init__(self, repo: pygit2.Repository, options: Optional[Options] = None) -> None:
        self.repo = repo
        self.opts = options or Options()
        self.mount_time = int(time.time())
        self._lock = threading.RLock()

        self._last_refresh = 0.0
        self._signature: object = None
        self._tables: Dict[str, _RefTable] = {}
        self._head: Optional[str] = None
        self._commit_list: Optional[List[str]] = None

        self._commit_info = _LRU(50_000)  # hex -> (tree hex, commit time)
        self._trees = _LRU(256)  # hex -> pygit2.Tree
        self._sizes = _LRU(50_000)  # blob hex -> size
        self._blobs: "OrderedDict[str, bytes]" = OrderedDict()
        self._blob_bytes = 0

    # ------------------------------------------------------------------ refs

    def _refresh(self) -> None:
        now = time.monotonic()
        if self._signature is not None and now - self._last_refresh < self.opts.refresh:
            return
        self._last_refresh = now

        buckets: Dict[str, Dict[str, str]] = {TOP_BRANCHES: {}, TOP_TAGS: {}, TOP_REMOTES: {}}
        prefixes = (
            ("refs/heads/", TOP_BRANCHES),
            ("refs/tags/", TOP_TAGS),
            ("refs/remotes/", TOP_REMOTES),
        )
        for name in self.repo.listall_references():
            for prefix, bucket in prefixes:
                if name.startswith(prefix):
                    try:
                        commit = self.repo.lookup_reference(name).peel(pygit2.Commit)
                    except (KeyError, ValueError, TypeError, pygit2.GitError):
                        break  # dangling, or points at a tree/blob: not browsable
                    buckets[bucket][name[len(prefix) :]] = str(commit.id)
                    break

        head: Optional[str] = None
        try:
            if not self.repo.head_is_unborn:
                head = str(self.repo.head.peel(pygit2.Commit).id)
        except (KeyError, ValueError, TypeError, pygit2.GitError):
            head = None

        signature = (head, tuple((k, tuple(sorted(v.items()))) for k, v in sorted(buckets.items())))
        if signature != self._signature:
            self._signature = signature
            self._tables = {k: _RefTable(v) for k, v in buckets.items()}
            self._head = head
            self._commit_list = None

    # --------------------------------------------------------------- commits

    def _commit_names(self) -> List[str]:
        if self._commit_list is None:
            tips = {self._head} if self._head else set()
            for table in self._tables.values():
                tips.update(table.refs.values())
            names: List[str] = []
            if tips:
                walker = self.repo.walk(None, SortMode.TIME)
                for tip in tips:
                    walker.push(pygit2.Oid(hex=tip))
                limit = self.opts.max_commits
                for commit in walker:
                    hexid = str(commit.id)
                    names.append(hexid)
                    self._commit_info.put(hexid, (str(commit.tree_id), commit.commit_time))
                    if limit and len(names) >= limit:
                        break
            self._commit_list = names
        return self._commit_list

    def _expand_commit(self, name: str) -> str:
        name = name.lower()
        if not (4 <= len(name) <= 40) or not set(name) <= _HEX:
            raise GitFsError(errno.ENOENT, name)
        try:
            return str(self.repo.expand_id(name)) if len(name) < 40 else name
        except (KeyError, ValueError, pygit2.GitError):
            raise GitFsError(errno.ENOENT, name) from None

    def _info(self, hexid: str) -> Tuple[str, int]:
        cached = self._commit_info.get(hexid)
        if cached is not None:
            return cached  # type: ignore[return-value]
        try:
            obj = self.repo[hexid]
        except (KeyError, ValueError, pygit2.GitError):
            raise GitFsError(errno.ENOENT, hexid) from None
        if not isinstance(obj, pygit2.Commit):
            raise GitFsError(errno.ENOENT, hexid)
        info = (str(obj.tree_id), obj.commit_time)
        self._commit_info.put(hexid, info)
        return info

    # ----------------------------------------------------------------- trees

    def _tree(self, hexid: str) -> pygit2.Tree:
        tree = self._trees.get(hexid)
        if tree is None:
            try:
                tree = self.repo[hexid]
            except (KeyError, ValueError, pygit2.GitError):
                raise GitFsError(errno.ENOENT, hexid) from None
            self._trees.put(hexid, tree)
        return tree  # type: ignore[return-value]

    def _git_node(self, commit: str, parts: List[str]) -> _GitNode:
        tree_id, mtime = self._info(commit)
        node = _GitNode(tree_id, MODE_TREE, mtime)
        for part in parts:
            if node.mode == MODE_GITLINK:
                raise GitFsError(errno.ENOENT, part)  # submodules are empty dirs
            if node.mode != MODE_TREE:
                raise GitFsError(errno.ENOTDIR, part)
            try:
                entry = self._tree(node.oid)[part]
            except KeyError:
                raise GitFsError(errno.ENOENT, part) from None
            node = _GitNode(str(entry.id), int(entry.filemode), mtime)
        return node

    # ------------------------------------------------------------- resolving

    def _root_names(self) -> List[str]:
        names = [TOP_COMMITS, TOP_BRANCHES, TOP_TAGS]
        if self._tables.get(TOP_REMOTES):
            names.append(TOP_REMOTES)
        if self._head:
            names.append(TOP_HEAD)
        return names

    def _resolve(self, path: str) -> _Node:
        parts = [p for p in path.split("/") if p]
        if not parts:
            return _VDir(self._root_names)
        top, rest = parts[0], parts[1:]

        if top == TOP_HEAD:
            if not self._head:
                raise GitFsError(errno.ENOENT, top)
            return self._git_node(self._head, rest)

        if top == TOP_COMMITS:
            if not rest:
                return _VDir(self._commit_names)
            return self._git_node(self._expand_commit(rest[0]), rest[1:])

        table = self._tables.get(top)
        if table is None or (top == TOP_REMOTES and not table):
            raise GitFsError(errno.ENOENT, top)
        hit = table.lookup(rest)
        if hit is None:
            raise GitFsError(errno.ENOENT, path)
        if hit[0] == "dir":
            prefix = hit[1]
            return _VDir(lambda t=table, p=prefix: t.children(p))
        return self._git_node(hit[1], hit[2])

    # ------------------------------------------------------------------ blobs

    def _blob_size(self, oid: str) -> int:
        size = self._sizes.get(oid)
        if size is None:
            try:
                size = self.repo.odb.read_header(pygit2.Oid(hex=oid))[1]
            except (KeyError, ValueError, pygit2.GitError):
                raise GitFsError(errno.EIO, oid) from None
            self._sizes.put(oid, size)
        return size  # type: ignore[return-value]

    def _blob(self, oid: str) -> bytes:
        data = self._blobs.get(oid)
        if data is not None:
            self._blobs.move_to_end(oid)
            return data
        try:
            data = self.repo[oid].data
        except (KeyError, ValueError, AttributeError, pygit2.GitError):
            raise GitFsError(errno.EIO, oid) from None
        self._blobs[oid] = data
        self._blob_bytes += len(data)
        # Evict least-recently-used blobs, but always keep the one just read so
        # sequential reads of a file bigger than the budget stay O(n).
        while self._blob_bytes > self.opts.cache_bytes and len(self._blobs) > 1:
            _, old = self._blobs.popitem(last=False)
            self._blob_bytes -= len(old)
        return data

    # ------------------------------------------------------------ public API

    def getattr(self, path: str) -> Attr:
        with self._lock:
            self._refresh()
            node = self._resolve(path)
            if isinstance(node, _VDir):
                return Attr(stat.S_IFDIR | 0o555, 4096, self.mount_time, 2)
            if node.mode in (MODE_TREE, MODE_GITLINK):
                return Attr(stat.S_IFDIR | 0o555, 4096, node.mtime, 2)
            size = self._blob_size(node.oid)
            if node.mode == MODE_LINK:
                return Attr(stat.S_IFLNK | 0o777, size, node.mtime, 1)
            perm = 0o555 if node.mode == MODE_EXEC else 0o444
            return Attr(stat.S_IFREG | perm, size, node.mtime, 1)

    def readdir(self, path: str) -> List[str]:
        with self._lock:
            self._refresh()
            node = self._resolve(path)
            if isinstance(node, _VDir):
                return list(node.listing())
            if node.mode == MODE_GITLINK:
                return []
            if node.mode != MODE_TREE:
                raise GitFsError(errno.ENOTDIR, path)
            return [entry.name for entry in self._tree(node.oid)]

    def read(self, path: str, size: int, offset: int) -> bytes:
        with self._lock:
            self._refresh()
            node = self._resolve(path)
            if isinstance(node, _VDir) or node.mode in (MODE_TREE, MODE_GITLINK):
                raise GitFsError(errno.EISDIR, path)
            return self._blob(node.oid)[offset : offset + size]

    def readlink(self, path: str) -> str:
        with self._lock:
            self._refresh()
            node = self._resolve(path)
            if isinstance(node, _VDir) or node.mode != MODE_LINK:
                raise GitFsError(errno.EINVAL, path)
            return os.fsdecode(self._blob(node.oid))
