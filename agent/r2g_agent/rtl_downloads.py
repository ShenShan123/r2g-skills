"""Inventory and discard completed RTL downloads, never arbitrary client paths."""
from __future__ import annotations

import configparser
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from .jobs import JobStore
from .paths import r2g_home
from .rtl_search import _clone_lock

_MARKER = ".r2g_clone_complete"
_URL = re.compile(r"https://(github\.com|gitlab\.com|gitee\.com)/([\w.-]+)/([\w.-]+?)(?:\.git)?/?")


class DownloadConflict(Exception):
    """A download that the service must keep."""


def identity(dest: Path) -> dict | None:
    """Read the legacy URL marker and local origin without invoking git or acquiring locks.

    Bind each UI action to one generation of one checkout. Owner__repo alone
    collides across hosts and is reused by subsequent downloads.
    """
    try:
        directory = dest.lstat()
        if dest.parent.is_symlink() or not stat.S_ISDIR(directory.st_mode):
            return None
        git, marker = dest / ".git", dest / _MARKER
        if not stat.S_ISDIR(git.lstat().st_mode):
            return None
        token = marker.lstat()
        for info in (token, (git / "HEAD").lstat(), (git / "config").lstat()):
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 65536:
                return None
        match = _URL.fullmatch(marker.read_text(encoding="utf8").rstrip("\n"))
        if not match:
            return None
        host, owner, name = match.groups()
        if owner in (".", "..") or name in (".", "..") or dest.name != f"{owner}__{name}":
            return None
        config = configparser.RawConfigParser()
        config.read_string((git / "config").read_text(encoding="utf8"))
        origin = _URL.fullmatch(config['remote "origin"']["url"])
        if not origin or origin.groups() != match.groups():
            return None
        # A fresh single-branch clone has no custom worktree, filters or
        # included configuration. Don't run Git with those local settings.
        if (config.defaults() or config.has_option("core", "worktree")
                or any(s != "core" and s != 'remote "origin"' and not s.startswith('branch "')
                       for s in config.sections())):
            return None
        repo = f"{owner}/{name}"
        url = f"https://{host}/{repo}"
        key = f"{url}:{directory.st_ino}:{token.st_dev}:{token.st_ino}:{token.st_ctime_ns}"
        return dict(id=hashlib.sha256(key.encode()).hexdigest(), repo=repo, url=url)
    except (OSError, UnicodeError, KeyError, configparser.Error):
        return None


def _inventory():
    root = r2g_home() / "rtl_sources"
    if root.is_dir() and not root.is_symlink():
        for dest in sorted(root.iterdir()):
            item = identity(dest)
            if item:
                yield dest, item


def _references(specs):
    root = (r2g_home() / "rtl_sources").resolve()
    folders, urls = set(), set()
    for spec in specs:
        for src in spec.get("sources", []):
            if src.get("path"):
                source = Path(src["path"])
                # Protect both a batch path containing a symlink and its target.
                for path in (source.absolute(), source.resolve()):
                    if root.is_relative_to(path):
                        folders.add("*")  # A batch reading the entire downloads folder.
                    elif path.is_relative_to(root):
                        folders.add(path.relative_to(root).parts[0])
        for url in (spec.get("collection") or {}).get("repositories", []):
            urls.add(url.rstrip("/").removesuffix(".git"))
    return folders, urls


def _in_use(dest, item, references):
    folders, urls = references
    return item["url"] in urls or dest.name in folders or "*" in folders


def downloads(store: JobStore) -> list[dict]:
    items = list(_inventory())
    if not items:
        return []
    with store.active_source_specs() as specs:
        references = _references(specs)
    return [dict(item, in_use=_clone_lock(dest).locked() or _in_use(dest, item, references))
            for dest, item in items]


def _clean(dest: Path) -> bool:
    """Check for worktree edits, ignored files and local commits, without network access."""
    # Linked worktrees share this checkout's object database. A detached
    # worktree may own commits even if the main branch matches its upstream.
    if os.path.lexists(dest / ".git" / "worktrees"):
        return False

    def git(*args):
        return subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
             "-c", "core.untrackedCache=false", *args],
            cwd=dest, env={"PATH": os.environ["PATH"], "GIT_DIR": ".git", "GIT_CONFIG_GLOBAL": os.devnull,
                           "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0",
                           "GIT_ALLOW_PROTOCOL": ""},
            capture_output=True, check=True, timeout=30).stdout

    try:
        # status intentionally ignores skip-worktree and assume-unchanged
        # entries. Neither flag is set on downloaded files.
        if any(row and not row.startswith(b"H ") for row in git("ls-files", "-v", "-z").split(b"\0")):
            return False
        status = git("status", "--porcelain=v1", "-z", "--ignored", "--untracked-files=all")
        if status not in (b"?? .r2g_clone_complete\0", b"!! .r2g_clone_complete\0"):
            return False
        head, upstream = git("rev-parse", "HEAD", "@{upstream}").splitlines()
        refs = git("for-each-ref", "--format=%(refname)").splitlines()
        return (head == upstream and sum(r.startswith(b"refs/heads/") for r in refs) == 1
                and all(r.startswith((b"refs/heads/", b"refs/remotes/origin/")) for r in refs))
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def delete(store: JobStore, download_id: str) -> None:
    if not re.fullmatch("[0-9a-f]{64}", download_id):
        raise FileNotFoundError
    found = next(((d, i) for d, i in _inventory() if i["id"] == download_id), None)
    if not found:
        raise FileNotFoundError
    dest, item = found
    lock = _clone_lock(dest)
    if not lock.acquire(blocking=False):
        raise DownloadConflict("正在下载或检查这个仓库，请稍后再试")
    try:
        if identity(dest) != item:
            raise FileNotFoundError
        if not _clean(dest):
            raise DownloadConflict("仓库存在本地修改或无法确认工作区干净，已保留下载")
        # Detach only this checkout under the submission lock. The expensive
        # recursive removal runs after the transaction has been released.
        tmp = Path(tempfile.mkdtemp(prefix=".removing-", dir=dest.parent))
        detached = tmp / dest.name
        try:
            with store.active_source_specs(deleting=True) as specs:
                if _in_use(dest, item, _references(specs)):
                    raise DownloadConflict("有任务正在使用这个仓库，请等任务结束后再删除")
                if identity(dest) != item:
                    raise FileNotFoundError
                dest.rename(detached)
            # Verify the object actually moved, even if another process
            # replaced the directory between the last lstat and the rename.
            if identity(detached) != item or not _clean(detached):
                if not os.path.lexists(dest):
                    detached.rename(dest)
                raise DownloadConflict("目录已变更，已停止删除")
            shutil.rmtree(detached)
        finally:
            if not os.path.lexists(detached):
                tmp.rmdir()
    finally:
        lock.release()
