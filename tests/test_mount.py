"""End-to-end: really mount the repo and use ordinary tools on it."""

import os
import shutil
import subprocess
import sys
import time

import pytest

pytestmark = [
    pytest.mark.fuse,
    pytest.mark.skipif(
        not os.path.exists("/dev/fuse") or not (shutil.which("fusermount3") or shutil.which("fusermount")),
        reason="FUSE not available",
    ),
]


def _unmount(path):
    for tool in ("fusermount3", "fusermount"):
        if shutil.which(tool):
            subprocess.run([tool, "-u", str(path)], capture_output=True)
            return


@pytest.fixture
def mounted(repo_path, tmp_path):
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    proc = subprocess.Popen(
        [sys.executable, "-m", "fuse_git_timemachine", str(repo_path), str(mnt), "--refresh", "0"],
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.time() + 10
        while not os.path.ismount(mnt):
            if proc.poll() is not None or time.time() > deadline:
                err = proc.stderr.read() if proc.stderr else ""
                pytest.skip(f"could not mount in this environment: {err.strip()}")
            time.sleep(0.05)
        yield mnt
    finally:
        _unmount(mnt)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_browse_with_normal_tools(mounted):
    assert sorted(os.listdir(mounted)) == ["HEAD", "branches", "commits", "tags"]
    assert (mounted / "tags" / "v1" / "README.md").read_text() == "# v1\n"
    assert (mounted / "HEAD" / "README.md").read_text() == "# v3\n"
    assert os.readlink(mounted / "tags" / "v2" / "app-link") == "src/app.py"
    assert os.access(mounted / "tags" / "v2" / "run.sh", os.X_OK)
    assert (mounted / "branches" / "feature" / "login" / "login.py").exists()


def test_diff_between_two_tags(mounted):
    out = subprocess.run(
        ["diff", "-r", str(mounted / "tags" / "v1"), str(mounted / "tags" / "v2")],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 1  # differences found
    assert "print('two')" in out.stdout


def test_read_only(mounted):
    with pytest.raises(OSError):
        (mounted / "HEAD" / "new.txt").write_text("x")
    with pytest.raises(OSError):
        (mounted / "HEAD" / "README.md").write_text("x")
    with pytest.raises(OSError):
        os.remove(mounted / "HEAD" / "README.md")


def test_cp_and_grep_work(mounted, tmp_path):
    shutil.copytree(mounted / "tags" / "v2", tmp_path / "copy", symlinks=True)
    assert (tmp_path / "copy" / "src" / "app.py").read_text() == "print('two')\n"
    out = subprocess.run(["grep", "-r", "-l", "print", str(mounted / "tags")], capture_output=True, text=True)
    assert out.stdout.count("app.py") == 2  # v1 and v2
