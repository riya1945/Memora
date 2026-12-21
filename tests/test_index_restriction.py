from unittest.mock import patch

from fastapi.testclient import TestClient

from memora.api import app


def test_index_rejects_folder_outside_allowed_roots(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    monkeypatch.setenv("MEMORA_ALLOWED_ROOTS", str(allowed))

    client = TestClient(app)
    with patch("memora.api.index_project") as mock_index:
        resp = client.post("/index", json={"root": str(outside), "name": "x"})

    assert resp.status_code == 403
    mock_index.assert_not_called()


def test_index_accepts_folder_inside_allowed_roots(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    project = allowed / "myproject"
    project.mkdir(parents=True)
    monkeypatch.setenv("MEMORA_ALLOWED_ROOTS", str(allowed))

    client = TestClient(app)
    with patch("memora.api.index_project") as mock_index:
        resp = client.post("/index", json={"root": str(project), "name": "myproject"})

    assert resp.status_code == 200
    mock_index.assert_called_once()