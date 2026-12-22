from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from memora.api import app
from memora.codespace import get_file_hash
from memora.agent.agent import _trim_common_lines


def test_trims_to_the_changed_line():
    old = "def add_values(a, b):\n    return a + b\n\ndef multiply_values(a, b):\n    return a * b"
    new = "def sum_values(a, b):\n    return a + b\n\ndef multiply_values(a, b):\n    return a * b"
    assert _trim_common_lines(old, new) == ("def add_values(a, b):", "def sum_values(a, b):")
    

def test_files_cannot_be_edited_without_an_approved_proposal(tmp_path):
    target = tmp_path / "demo.py"
    target.write_text("x = 1\n")
    old_hash = get_file_hash(target.read_text())

    fake_service = MagicMock()
    fake_service.store.get_project.return_value = {
        "id": "proj-1", "name": "demo", "root_path": str(tmp_path)
    }

    client = TestClient(app)
    with patch("memora.api.get_service", return_value=fake_service):
        resp = client.post("/apply_edit", json={
            "project_id": "proj-1",
            "user_path": "demo.py",
            "new_content": "x = 'hacked'\n",
            "expected_old_hash": old_hash,
        })

    # The file must be unchanged: no approval happened.
    assert target.read_text() == "x = 1\n"
    assert resp.status_code in (404, 405)