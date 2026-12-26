"""Exercise download management against isolated shallow clones, entirely offline."""
import os
import subprocess

import pytest
from fastapi.testclient import TestClient

from r2g_agent import rtl_downloads, rtl_search, server, tools
from r2g_agent.jobs import JobStore

API = "/api/rtl/downloads"
URL = "https://github.com/test/rtl"
MARKER = ".r2g_clone_complete"


def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
                   cwd=folder, env={"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull,
                                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "file"},
                   capture_output=True, check=True)


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(tools.RT, "store", JobStore())
    return TestClient(server.app)


@pytest.fixture()
def dest(tmp_path, r2g_home):
    origin = tmp_path / "upstream"
    (origin / "src").mkdir(parents=True)
    (origin / "src" / "top.v").write_text("module top; endmodule\n")
    (origin / ".gitignore").write_text("*.tmp\n")
    git(origin, "init")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "initial")
    clone = r2g_home / "rtl_sources" / "test__rtl"
    git(tmp_path, "clone", "--depth", "1", "--single-branch", "--no-tags", origin.as_uri(), str(clone))
    git(clone, "remote", "set-url", "origin", URL + ".git")
    (clone / MARKER).write_text(URL + "/\n")
    return clone


def listing(client):
    response = client.get(API)
    assert response.status_code == 200
    return response.json()["downloads"]


def target(client):
    return API + "/" + listing(client)[0]["id"]


def test_delete_one_real_download(client, dest, tmp_path):
    (dest.parent / "manual").mkdir()
    [item] = listing(client)
    assert item == {"id": item["id"], "repo": "test/rtl", "url": URL, "in_use": False}
    assert len(item["id"]) == 64 and int(item["id"], 16)
    url = target(client)
    assert client.delete(url).json() == {"deleted": True}
    assert not dest.exists()
    assert (dest.parent / "manual").exists() and (tmp_path / "upstream" / "src" / "top.v").exists()
    assert listing(client) == []
    assert client.delete(url).status_code == 404


@pytest.mark.parametrize("part", [MARKER, ".git", ".git/config", ".git/HEAD", "checkout", "rtl_sources"])
def test_reject_links(client, dest, tmp_path, part):
    url = target(client)
    path = {"rtl_sources": dest.parent, "checkout": dest}.get(part, dest / part)
    saved = path.rename(tmp_path / "outside")
    path.symlink_to(saved)
    assert not listing(client)
    assert client.delete(url).status_code == 404
    assert saved.exists() and path.is_symlink()


@pytest.mark.parametrize("change", ["incomplete", "owner", "host", "name", "invalid", "unsupported"])
def test_invalid_download_is_never_listed(client, dest, change):
    url = target(client)
    if change == "incomplete":
        (dest / MARKER).unlink()
    elif change == "owner":
        (dest / MARKER).write_text("https://github.com/other/rtl")
    elif change == "host":
        git(dest, "remote", "set-url", "origin", URL.replace("github", "gitlab"))
    elif change == "name":
        dest = dest.rename(dest.parent / "test__rtl.part-1-1")
    elif change == "invalid":
        (dest / ".git" / "config").write_text("bad config")
    elif change == "unsupported":
        git(dest, "remote", "set-url", "origin", "https://example.org/test/rtl")
        (dest / MARKER).write_text("https://example.org/test/rtl")
    assert not listing(client)
    assert client.delete(url).status_code == 404
    assert dest.is_dir()


def test_opaque_id_cannot_target_paths_or_replacement(client, dest):
    url = target(client)
    for bad in [dest.name, "0" * 64]:
        assert client.delete(API + "/" + bad).status_code == 404
    assert client.delete(API + "/..%2Ftest__rtl").status_code in (404, 405)
    (dest / MARKER).unlink()
    (dest / MARKER).write_text(URL)
    assert url != target(client)
    assert client.delete(url).status_code == 404
    assert dest.is_dir()


def test_reuse_only_matching_origin(client, dest, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Existing checkout should not cause a network call")

    monkeypatch.setattr(rtl_search.subprocess, "run", offline)
    rtl_search._clone(URL, dest)
    rtl_search._clone(URL + ".git/", dest)
    with pytest.raises(ValueError, match="不匹配"):
        rtl_search._clone(URL.replace("github", "gitlab"), dest)
    assert listing(client)[0]["url"] == URL


@pytest.mark.parametrize("kind", ["ignored", "new", "edited", "committed", "branch", "stash",
                                  "skip-worktree", "assume-unchanged"])
def test_preserve_local_changes(client, dest, kind):
    url = target(client)
    if kind in ("ignored", "new"):
        (dest / ("result.tmp" if kind == "ignored" else "note.txt")).write_text("local")
    elif kind == "branch":
        git(dest, "branch", "work")
    else:
        if kind in ("skip-worktree", "assume-unchanged"):
            git(dest, "update-index", "--" + kind, "src/top.v")
        (dest / "src" / "top.v").write_text("local")
        if kind == "committed":
            git(dest, "commit", "-am", "work")
        if kind == "stash":
            git(dest, "stash")
    assert client.delete(url).status_code == 409
    assert dest.is_dir()


def test_protect_detached_worktree_with_its_own_commit(client, dest, tmp_path):
    # A detached worktree has no branch ref in the main checkout, but its
    # commit objects and index are stored in the main checkout's .git.
    url = target(client)
    other = tmp_path / "linked"
    git(dest, "worktree", "add", "--detach", str(other))
    (other / "src/top.v").write_text("module locally_changed; endmodule\n")
    git(other, "commit", "-am", "only in the linked worktree")
    assert client.delete(url).status_code == 409
    git(other, "cat-file", "-e", "HEAD:src/top.v")


@pytest.mark.parametrize("state", ["pending", "running", "cancelling", "finalizing"])
def test_protect_job_sources(client, dest, state):
    url = target(client)
    spec = {"sources": [{"path": str(dest / "src" / "top.v")}]}
    jid = tools.RT.store.create_job("test", spec, [])
    tools.RT.store.set_job(jid, state)
    assert listing(client)[0]["in_use"]
    assert client.delete(url).status_code == 409
    assert dest.is_dir()
    tools.RT.store.set_job(jid, "done")
    assert client.delete(url).status_code == 200
    with pytest.raises(ValueError, match="已删除"):
        tools.RT.store.create_job("late submit", spec, [])


@pytest.mark.parametrize("reserve", ["path", "repo", "alias", "batch"])
def test_protect_unadmitted_collection_and_batch(client, dest, tmp_path, reserve):
    url = target(client)
    spec = {"sources": [], "collection": {"target": 1, "max_attempts": 2, "repositories": []}}
    if reserve == "repo":
        spec["collection"]["repositories"] = [URL + ".git/"]
    else:
        alias = tmp_path / "alias"
        alias.symlink_to(dest)
        path = {"alias": alias / "src", "path": dest / "src", "batch": dest.parent}[reserve]
        spec["sources"].append({"path": str(path)})
    tools.RT.store.create_job("reserve", spec, [])
    assert listing(client)[0]["in_use"]
    assert client.delete(url).status_code == 409
    assert dest.is_dir()


def test_download_under_inspection(client, dest):
    url = target(client)
    with rtl_search._clone_lock(dest):
        assert listing(client)[0]["in_use"]
        assert client.delete(url).status_code == 409
    assert dest.exists()


def test_job_appearing_during_git_checks_blocks_delete(client, dest, monkeypatch):
    url = target(client)

    def started(_):
        JobStore().create_job("other worker", {"sources": [{"path": str(dest)}]}, [])
        return True

    monkeypatch.setattr(rtl_downloads, "_clean", started)
    assert client.delete(url).status_code == 409
    assert dest.exists()


def test_change_between_check_and_rename_is_preserved(client, dest, monkeypatch):
    url = target(client)
    clean = rtl_downloads._clean

    def concurrent_edit(folder):
        ok = clean(folder)
        if folder == dest:
            (dest / "my-work.txt").write_text("keep")
        return ok

    monkeypatch.setattr(rtl_downloads, "_clean", concurrent_edit)
    assert client.delete(url).status_code == 409
    assert (dest / "my-work.txt").read_text() == "keep"
