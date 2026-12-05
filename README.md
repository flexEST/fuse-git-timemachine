# fuse-git-timemachine

Mount a Git repository and get **every commit, branch and tag as a live, browsable directory** — without checking anything out.

```console
$ mkdir ~/tm && fuse-git-timemachine ~/code/myproject ~/tm &
$ ls ~/tm
HEAD  branches  commits  tags
$ diff -r ~/tm/tags/v1.0 ~/tm/tags/v2.0          # compare two releases with plain diff
$ grep -rn "TODO" ~/tm/tags/*/src               # search every release at once
$ cp -a ~/tm/commits/a1b2c3d/src /tmp/old-src   # grab an old version of a folder
$ cat ~/tm/branches/feature/login/README.md     # read a file on another branch
```

Because contents are read straight from Git's object database, there is no `git checkout`, no working-tree churn, and no disk space spent on extra copies. Any tool that understands files — editors, `diff`, `grep`, `rsync`, build systems, file managers — now understands your history.

## Layout

```
mountpoint/
├── HEAD/                    tree of the currently checked-out commit
├── branches/
│   ├── main/                one directory per local branch
│   └── feature/login/       branch names containing "/" become nested directories
├── remotes/origin/main/     remote-tracking branches (only shown if any exist)
├── tags/
│   ├── v1.0/                lightweight and annotated tags (peeled to their commit)
│   └── v2.0/
└── commits/
    └── <40-char hash>/      every commit; any unique prefix of 4+ chars also works
```

Details:

- **Read-only.** Every directory and file is read-only; writes fail with `EROFS`.
- **Timestamps.** Every file and directory inside a commit has that commit's time as its mtime, so `ls -lt` and `find -newer` behave sensibly.
- **Permissions.** Files are `r--r--r--`, or `r-xr-xr-x` if Git records the executable bit.
- **Symlinks** are real symlinks (`readlink` works).
- **Submodules** appear as empty directories.
- **Live refs.** New commits, branches and tags show up while the filesystem is mounted (refs are re-read every `--refresh` seconds).
- **`commits/` listing** shows up to `--max-commits` entries (newest first, default 10,000) so huge repositories don't produce million-entry directories. You can always open *any* commit directly by hash, listed or not: `ls commits/1a2b3c4d`.

## Install

You need a FUSE implementation on your system, then:

```console
pip install .          # from a clone of this repo
```

| OS | FUSE |
|----|------|
| Debian / Ubuntu | `sudo apt install fuse3` |
| Fedora | `sudo dnf install fuse3` |
| Arch | `sudo pacman -S fuse3` |
| macOS | [macFUSE](https://osxfuse.github.io/) (not tested by the author) |

Python 3.9+ is required. The Python dependencies (`pygit2`, `mfusepy`) install automatically; both ship binary wheels for common platforms. Windows is not supported.

## Usage

```
fuse-git-timemachine [options] REPO MOUNTPOINT
```

`REPO` can be a working tree, a `.git` directory or a bare repository. `MOUNTPOINT` must be an existing directory.

| Option | Meaning |
|--------|---------|
| `-b`, `--background` | Detach and run in the background (default: stay in the foreground, stop with Ctrl-C) |
| `-d`, `--debug` | Log every filesystem call (implies foreground) |
| `--allow-other` | Let other users access the mount (needs `user_allow_other` in `/etc/fuse.conf`) |
| `--max-commits N` | Max entries listed in `commits/` (`0` = unlimited, default `10000`) |
| `--refresh SECONDS` | How often refs are re-read (default `2`) |
| `--cache-mb MB` | In-memory blob cache size (default `64`) |

Unmount with:

```console
fusermount3 -u ~/tm        # Linux  (or: fusermount -u ~/tm)
umount ~/tm                # macOS
```

You can also run it as a module: `python -m fuse_git_timemachine REPO MOUNTPOINT`.

## Recipes

```console
# What did this file look like in each release?
for t in ~/tm/tags/*; do echo "== $t"; head -n3 "$t/src/config.py"; done

# Which releases contain a given file?
ls ~/tm/tags/*/docs/CHANGELOG.md

# Run the test-suite of an old release without touching your working tree
cd ~/tm/tags/v1.2 && cp -a . /tmp/v1.2 && cd /tmp/v1.2 && make test

# Compare a feature branch to main with a visual diff tool
meld ~/tm/branches/main ~/tm/branches/feature/login

# Open the commit a bug report mentions
xdg-open ~/tm/commits/9f3c2a1
```

Because the mount is read-only, copy a snapshot out (as in the third recipe) before building or editing.

## How it works

The code is split in two so the interesting part is testable without FUSE:

- `model.py` — `GitView`, a pure-Python model of the virtual tree. It answers `getattr` / `readdir` / `read` / `readlink` using [pygit2](https://www.pygit2.org/) (libgit2). Blob sizes come from the object-database header, so `ls -l` doesn't read file contents. Blob contents are read on demand into a size-bounded LRU cache.
- `fs.py` — a thin adapter that exposes `GitView` through [mfusepy](https://github.com/mxmlnkn/mfusepy), a maintained fusepy fork that supports libfuse 2 and 3.

The filesystem runs single-threaded (`nothreads`) because libgit2 handles are not meant to be shared between threads; requests are cheap and cached, so this is not a bottleneck for interactive use.

## Limitations

- Read-only by design.
- Git filters are not applied: files appear exactly as stored in the repository (so Git LFS files are the small pointer files, and CRLF/`.gitattributes` conversions are not performed).
- Submodule contents are not mounted.
- Very large files are read into memory when first accessed (the cache always keeps the file currently being read).
- File names that are not valid UTF-8 may not be listed correctly.

## Development

```console
pip install -e ".[dev]"
ruff check . && ruff format --check .
pytest                  # unit tests + real mount tests (skipped automatically if FUSE isn't usable)
```

Tests build throw-away repositories with the `git` CLI. `tests/test_view.py` exercises the virtual tree directly; `tests/test_mount.py` mounts it and drives it with `diff`, `grep`, `cp` and friends.

## License

MIT — see [LICENSE](LICENSE).
