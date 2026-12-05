import os
import subprocess
from pathlib import Path

import pygit2
import pytest

BASE_TIME = 1_700_000_000


def git(repo: Path, *args: str, when: int = BASE_TIME) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_AUTHOR_DATE": f"{when} +0000",
        "GIT_COMMITTER_DATE": f"{when} +0000",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    out = subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True)
    return out.stdout.strip()


def commit_all(repo: Path, message: str, when: int) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message, when=when)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo_path(tmp_path: Path) -> Path:
    """History:  c1 (v1) -> c2 (v2, annotated) -> c3 (main HEAD);  feature/login branches off c2."""
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")

    (r / "README.md").write_text("# v1\n")
    (r / "src").mkdir()
    (r / "src" / "app.py").write_text("print('one')\n")
    c1 = commit_all(r, "first", BASE_TIME)
    git(r, "tag", "v1")

    (r / "README.md").write_text("# v2\n")
    (r / "src" / "app.py").write_text("print('two')\n")
    (r / "run.sh").write_text("#!/bin/sh\necho hi\n")
    (r / "run.sh").chmod(0o755)
    os.symlink("src/app.py", r / "app-link")
    c2 = commit_all(r, "second", BASE_TIME + 100)
    git(r, "tag", "-a", "v2", "-m", "release two", when=BASE_TIME + 100)

    git(r, "checkout", "-q", "-b", "feature/login")
    (r / "login.py").write_text("def login(): ...\n")
    commit_all(r, "login", BASE_TIME + 150)
    git(r, "checkout", "-q", "main")

    (r / "README.md").write_text("# v3\n")
    (r / "big.bin").write_bytes(bytes(range(256)) * 64)  # 16 KiB
    # a submodule entry (gitlink) without needing a real submodule; staged after
    # `add -A` because that would drop an entry that has no working-tree counterpart
    git(r, "add", "-A")
    git(r, "update-index", "--add", "--cacheinfo", f"160000,{c1},vendor/lib")
    git(r, "commit", "-q", "-m", "third", when=BASE_TIME + 200)

    (r / ".c1").write_text(c1)
    (r / ".c2").write_text(c2)
    return r


@pytest.fixture
def repo(repo_path: Path) -> pygit2.Repository:
    return pygit2.Repository(str(repo_path))


@pytest.fixture
def c1(repo_path: Path) -> str:
    return (repo_path / ".c1").read_text()


@pytest.fixture
def c2(repo_path: Path) -> str:
    return (repo_path / ".c2").read_text()
