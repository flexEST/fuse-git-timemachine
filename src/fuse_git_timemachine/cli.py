"""Command line entry point: ``fuse-git-timemachine REPO MOUNTPOINT``."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import List, Optional

import pygit2

from . import __version__
from .model import GitView, Options


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="fuse-git-timemachine",
        description=(
            "Mount a Git repository so every commit, branch and tag is a browsable "
            "read-only directory, without checking anything out."
        ),
    )
    p.add_argument("repo", help="path to a Git repository (working tree, .git dir or bare repo)")
    p.add_argument("mountpoint", help="existing empty directory to mount on")
    p.add_argument("-b", "--background", action="store_true", help="detach and run in the background")
    p.add_argument("-d", "--debug", action="store_true", help="log every filesystem call (implies foreground)")
    p.add_argument(
        "--allow-other",
        action="store_true",
        help="let other users access the mount (needs user_allow_other in /etc/fuse.conf)",
    )
    p.add_argument(
        "--max-commits",
        type=int,
        default=10_000,
        metavar="N",
        help="max entries listed in commits/ (0 = unlimited, default: %(default)s); any commit can still be opened by hash",
    )
    p.add_argument(
        "--refresh",
        type=float,
        default=2.0,
        metavar="SECONDS",
        help="how often to re-read refs so new commits show up (default: %(default)s)",
    )
    p.add_argument("--cache-mb", type=int, default=64, metavar="MB", help="blob cache size (default: %(default)s)")
    p.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    git_dir = pygit2.discover_repository(args.repo)
    if git_dir is None:
        print(f"error: {args.repo!r} is not inside a Git repository", file=sys.stderr)
        return 2
    if not os.path.isdir(args.mountpoint):
        print(f"error: mountpoint {args.mountpoint!r} is not a directory (create it first)", file=sys.stderr)
        return 2

    # Imported late so --help / --version work even if libfuse is missing.
    from mfusepy import FUSE

    from .fs import GitTimeMachine

    repo = pygit2.Repository(git_dir)
    view = GitView(
        repo,
        Options(max_commits=args.max_commits, refresh=args.refresh, cache_bytes=args.cache_mb * 1024 * 1024),
    )
    ops = GitTimeMachine(view)
    if args.debug:
        from mfusepy import LoggingMixIn

        logging.basicConfig(level=logging.DEBUG)

        class _Logged(LoggingMixIn, GitTimeMachine):
            pass

        ops = _Logged(view)

    name = os.path.basename((repo.workdir or repo.path).rstrip("/"))
    options = {"ro": True, "fsname": f"git-timemachine:{name}"}
    if args.allow_other:
        options["allow_other"] = True
    # Commit contents are immutable; ref directories are not, so keep kernel caches short.
    timeout = max(int(args.refresh), 1)
    options["attr_timeout"] = timeout
    options["entry_timeout"] = timeout

    try:
        FUSE(
            ops,
            os.path.abspath(args.mountpoint),
            foreground=args.debug or not args.background,
            nothreads=True,
            **options,
        )
    except RuntimeError as exc:
        print(f"error: could not mount: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
