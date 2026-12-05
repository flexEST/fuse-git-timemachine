import errno
import stat

import pytest

from fuse_git_timemachine import GitFsError, GitView, Options

from .conftest import BASE_TIME, commit_all, git


@pytest.fixture
def view(repo):
    return GitView(repo, Options(refresh=0))


def read_all(view, path):
    return view.read(path, view.getattr(path).size, 0)


def errno_of(fn, *args):
    with pytest.raises(GitFsError) as exc:
        fn(*args)
    return exc.value.errno


def test_root_layout(view):
    assert sorted(view.readdir("/")) == ["HEAD", "branches", "commits", "tags"]


def test_branches_are_nested_directories(view):
    assert view.readdir("/branches") == ["feature", "main"]
    assert view.readdir("/branches/feature") == ["login"]
    assert "login.py" in view.readdir("/branches/feature/login")
    assert "login.py" not in view.readdir("/branches/main")


def test_tags_include_annotated_tags_peeled_to_commits(view):
    assert view.readdir("/tags") == ["v1", "v2"]
    assert read_all(view, "/tags/v2/README.md") == b"# v2\n"


def test_time_travel_same_path_different_content(view):
    assert read_all(view, "/tags/v1/src/app.py") == b"print('one')\n"
    assert read_all(view, "/tags/v2/src/app.py") == b"print('two')\n"
    assert read_all(view, "/HEAD/README.md") == b"# v3\n"
    assert read_all(view, "/branches/main/README.md") == b"# v3\n"


def test_head_matches_branch(view, repo):
    head = str(repo.head.target)
    assert read_all(view, f"/commits/{head}/README.md") == read_all(view, "/HEAD/README.md")


def test_commits_listing_is_newest_first_and_complete(view, repo):
    names = view.readdir("/commits")
    assert len(names) == 4  # c1, c2, feature, c3
    assert names[0] == str(repo.head.target)
    assert all(len(n) == 40 for n in names)


def test_commit_lookup_by_unique_prefix(view, c1):
    assert read_all(view, f"/commits/{c1[:8]}/README.md") == b"# v1\n"
    assert read_all(view, f"/commits/{c1.upper()}/README.md") == b"# v1\n"


def test_commit_lookup_rejects_garbage(view):
    for bad in ("zzzz", "abc", "main", "HEAD", "1234567890123456789012345678901234567890"):
        assert errno_of(view.getattr, f"/commits/{bad}") == errno.ENOENT


def test_commits_limit_only_affects_listing(repo, c1):
    v = GitView(repo, Options(max_commits=2, refresh=0))
    assert len(v.readdir("/commits")) == 2
    assert v.readdir(f"/commits/{c1}/src") == ["app.py"]


def test_modes_and_sizes(view):
    f = view.getattr("/tags/v2/README.md")
    assert stat.S_ISREG(f.mode) and f.size == len(b"# v2\n") and f.mode & 0o222 == 0
    x = view.getattr("/tags/v2/run.sh")
    assert x.mode & 0o111 == 0o111
    d = view.getattr("/tags/v2/src")
    assert stat.S_ISDIR(d.mode) and d.mode & 0o222 == 0
    assert view.getattr("/HEAD/big.bin").size == 16 * 1024


def test_mtime_is_commit_time(view):
    assert view.getattr("/tags/v1/README.md").mtime == BASE_TIME
    assert view.getattr("/tags/v2/src/app.py").mtime == BASE_TIME + 100
    assert view.getattr("/HEAD").mtime == BASE_TIME + 200


def test_symlink(view):
    a = view.getattr("/tags/v2/app-link")
    assert stat.S_ISLNK(a.mode)
    assert view.readlink("/tags/v2/app-link") == "src/app.py"
    assert errno_of(view.readlink, "/tags/v2/README.md") == errno.EINVAL


def test_submodule_is_empty_directory(view):
    assert stat.S_ISDIR(view.getattr("/HEAD/vendor/lib").mode)
    assert view.readdir("/HEAD/vendor/lib") == []
    assert errno_of(view.getattr, "/HEAD/vendor/lib/x") == errno.ENOENT


def test_partial_reads(view):
    data = bytes(range(256)) * 64
    assert view.read("/HEAD/big.bin", 10, 0) == data[:10]
    assert view.read("/HEAD/big.bin", 100, 16_300) == data[16_300:]
    assert view.read("/HEAD/big.bin", 10, 99_999) == b""


def test_errors(view):
    assert errno_of(view.getattr, "/nope") == errno.ENOENT
    assert errno_of(view.getattr, "/tags/v9") == errno.ENOENT
    assert errno_of(view.getattr, "/tags/v1/missing.txt") == errno.ENOENT
    assert errno_of(view.getattr, "/tags/v1/README.md/x") == errno.ENOTDIR
    assert errno_of(view.readdir, "/tags/v1/README.md") == errno.ENOTDIR
    assert errno_of(view.read, "/tags/v1/src", 10, 0) == errno.EISDIR
    assert errno_of(view.read, "/tags", 10, 0) == errno.EISDIR
    assert errno_of(view.getattr, "/remotes") == errno.ENOENT  # no remotes -> hidden


def test_picks_up_new_commits_and_branches(view, repo_path):
    assert len(view.readdir("/commits")) == 4
    git(repo_path, "checkout", "-q", "-b", "hotfix")
    (repo_path / "fix.txt").write_text("fixed\n")
    commit_all(repo_path, "hotfix", BASE_TIME + 300)
    assert "hotfix" in view.readdir("/branches")
    assert read_all(view, "/branches/hotfix/fix.txt") == b"fixed\n"
    assert len(view.readdir("/commits")) == 5
    git(repo_path, "tag", "-d", "v1")
    assert view.readdir("/tags") == ["v2"]


def test_remote_branches_appear_under_remotes(view, repo_path):
    git(repo_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo_path, "update-ref", "refs/remotes/origin/dev/x", "v1")
    assert "remotes" in view.readdir("/")
    assert view.readdir("/remotes") == ["origin"]
    assert view.readdir("/remotes/origin") == ["dev", "main"]
    assert read_all(view, "/remotes/origin/dev/x/README.md") == b"# v1\n"


def test_blob_cache_eviction_keeps_reads_correct(repo):
    v = GitView(repo, Options(refresh=0, cache_bytes=10))
    for _ in range(3):
        assert read_all(v, "/tags/v1/src/app.py") == b"print('one')\n"
        assert read_all(v, "/tags/v2/src/app.py") == b"print('two')\n"
        assert read_all(v, "/HEAD/big.bin")[:3] == b"\x00\x01\x02"


def test_empty_repository(tmp_path):
    import pygit2

    r = pygit2.init_repository(str(tmp_path / "empty"))
    v = GitView(r, Options(refresh=0))
    assert sorted(v.readdir("/")) == ["branches", "commits", "tags"]
    assert v.readdir("/commits") == []
    assert errno_of(v.getattr, "/HEAD") == errno.ENOENT
