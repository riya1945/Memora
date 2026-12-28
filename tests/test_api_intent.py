from types import SimpleNamespace
from unittest.mock import patch,MagicMock

from fastapi.testclient import TestClient

from memora.api import app, is_edit_intent


REPRODUCTION_MESSAGE = (
    "Explain how `build_graph()` works in `src/memora/agent/agent.py`. "
    "Trace the flow from receiving a user message to executing a tool and "
    "returning the final response. Base your explanation on the actual source code. "
    "Do not modify any files."
)

LEGITIMATE_PROPOSAL_MESSAGE = (
    'In `src/memora/agent/agent.py`, change the default `MEMORA_NUM_CTX` value '
    'from `"8192"` to `"4096"`. Do not apply the change directly. '
    "Create an edit proposal for my approval."
)


def test_is_edit_intent_ignores_negated_edit_phrases():
    assert is_edit_intent(REPRODUCTION_MESSAGE, "code") is False
    assert is_edit_intent("Inspect `src/memora/api.py`, don't change anything.", "code") is False
    assert is_edit_intent("Read `src/memora/api.py` without editing it.", "code") is False
    assert is_edit_intent("Check `src/memora/api.py`. No files should be changed.", "code") is False
    assert is_edit_intent("Explain `src/memora/api.py` and never modify anything.", "code") is False


def test_is_edit_intent_preserves_legitimate_edit_requests():
    assert is_edit_intent(LEGITIMATE_PROPOSAL_MESSAGE, "code") is True
    assert is_edit_intent("Modify `src/memora/api.py` without editing unrelated code.", "code") is True
    assert is_edit_intent("Rename `run_agent` to `execute_agent` in `src/memora/agent/agent.py`.", "code") is True
    assert is_edit_intent(LEGITIMATE_PROPOSAL_MESSAGE, "everyday") is False


def test_agent_endpoint_routes_negated_investigation_without_editing(tmp_path):
    client = TestClient(app)
    fake_project = {"id": "proj-1", "name": "Memora", "root_path": str(tmp_path)}
    fake_service = MagicMock()
    fake_service.store.get_project.return_value = fake_project
    fake_service.store.list_pending_proposals.return_value = []
    with (
        patch("memora.api.get_service", return_value=fake_service),
            patch(
            "memora.api.build_code_context_with_sources",
            return_value=("--- FUNCTION: src/memora/agent/agent.py | build_graph ---\ndef build_graph(): ...\n", []),
        ),
        patch("memora.api.generate_edit") as mock_generate_edit,
        patch(
            "memora.api.run_agent",
            return_value={"messages": [SimpleNamespace(content="build_graph wires model and tools.")]},
        ) as mock_run_agent,
    ):
        resp = client.post(
            "/agent",
            json={"message": REPRODUCTION_MESSAGE, "mode": "code", "project_id": "proj-1"},
        )

    assert resp.status_code == 200
    assert resp.json()["answer"] == "build_graph wires model and tools."
    mock_run_agent.assert_called_once()
    mock_generate_edit.assert_not_called()

def test_agent_endpoint_routes_legitimate_edit_proposal_request(tmp_path):
    client = TestClient(app)
    fake_project = {"id": "proj-1", "name": "Memora", "root_path": str(tmp_path)}
    fake_service = MagicMock()
    fake_service.store.get_project.return_value = fake_project
    fake_service.store.list_pending_proposals.return_value = [
        {
            "id": "prop-1",
            "user_path": "src/memora/agent/agent.py",
            "diff": "--- a\n+++ b\n",
            "status": "pending",
            "created_at": "2026-12-08T00:00:00Z",
        }
    ]

    with (
        patch("memora.api.get_service", return_value=fake_service),
        patch("memora.api.read_file_for_edit", return_value='num_ctx=int(os.getenv("MEMORA_NUM_CTX", "8192"))'),
        patch(
            "memora.api.generate_edit",
            return_value={
                "old_text": 'num_ctx=int(os.getenv("MEMORA_NUM_CTX", "8192"))',
                "new_text": 'num_ctx=int(os.getenv("MEMORA_NUM_CTX", "4096"))',
            },
        ) as mock_generate_edit,
        patch("memora.api.propose_edit") as mock_propose_edit,
        patch("memora.api.run_agent") as mock_run_agent,
    ):
        mock_propose_edit.invoke.return_value = {"proposal_id": "prop-1", "status": "pending"}
        resp = client.post(
            "/agent",
            json={"message": LEGITIMATE_PROPOSAL_MESSAGE, "mode": "code", "project_id": "proj-1"},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["answer"] == "I've prepared an edit proposal. Review the diff before approving it."
    assert len(data["proposals"]) == 1
    mock_generate_edit.assert_called_once()
    mock_propose_edit.invoke.assert_called_once()
    mock_run_agent.assert_not_called()

def test_agent_endpoint_skips_model_when_nothing_retrieved(tmp_path):
    client = TestClient(app)
    fake_project = {"id": "proj-1", "name": "Memora", "root_path": str(tmp_path)}
    fake_service = MagicMock()
    fake_service.store.get_project.return_value = fake_project
    fake_service.store.list_pending_proposals.return_value = []
    with (
        patch("memora.api.get_service", return_value=fake_service),
        patch("memora.api.build_code_context_with_sources", return_value=("", [])),
        patch("memora.api.run_agent") as mock_run_agent,
    ):
        resp = client.post(
            "/agent",
            json={"message": "Where is the Stripe payment code?",
                  "mode": "code", "project_id": "proj-1"},
        )

    assert resp.status_code == 200
    assert "couldn't find anything" in resp.json()["answer"]
    mock_run_agent.assert_not_called()