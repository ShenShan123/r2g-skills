"""The web API serves checked ZIPs, never a path supplied by the client."""
from hashlib import sha256

from fastapi.testclient import TestClient
import pytest

from r2g_agent import server


@pytest.fixture
def downloads(tmp_path, monkeypatch):
    monkeypatch.setenv("R2G_REPO", str(tmp_path))
    folder = tmp_path/"dist/skills"
    folder.mkdir(parents=True)
    return TestClient(server.app), folder


def make_package(folder, name):
    path = folder / f"r2g-{name}.zip"
    path.write_bytes(b"PK"+name.encode())
    h = sha256(path.read_bytes()).hexdigest()
    path.with_suffix(".zip.sha256").write_text(f"{h}  {path.name}\n")
    return path


def test_one_permitted_zip_per_skill(downloads):
    client, folder = downloads
    assert client.get("/api/skills").json() == []
    names = ("rtl-acquire", "eda-install", "signoff-loop", "def-graph")
    for name in names:
        make_package(folder, name)
    make_package(folder, "other")
    listing = client.get("/api/skills").json()
    assert [d["name"] for d in listing] == list(names)
    for d in listing:
        resp = client.get(f"/api/skills/{d['name']}/download")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/zip"
        assert resp.headers["content-disposition"] == f'attachment; filename="r2g-{d["name"]}.zip"'
        assert len(resp.content) == d["bytes"] and sha256(resp.content).hexdigest() == d["sha256"]
    assert client.get("/api/skills/other/download").status_code == 404


def test_never_serve_partial_corrupt_or_linked_packages(downloads):
    client, folder = downloads
    url = "/api/skills/rtl-acquire/download"
    assert client.get(url).status_code == 404
    path = make_package(folder, "rtl-acquire")
    path.write_bytes(b"partial")
    assert client.get(url).status_code == 409
    checksum = path.with_suffix(".zip.sha256")
    checksum.write_text("not a checksum")
    assert client.get(url).status_code == 409
    assert not client.get("/api/skills").json()
    make_package(folder, "rtl-acquire")
    for file in (path, checksum):
        original = folder.parent / file.name
        file.rename(original)
        file.symlink_to(original)
        assert client.get(url).status_code == 404
        assert client.get("/api/skills").json() == []
        file.unlink()
        original.rename(file)
