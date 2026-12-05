"""fuse-git-timemachine: browse every commit, branch and tag of a Git repo as a directory."""

__version__ = "0.1.0"

from .model import GitFsError, GitView, Options  # noqa: E402,F401

__all__ = ["GitFsError", "GitView", "Options", "__version__"]
