from memora.memory.store import MemoryStore
import os
import pytest

if not (os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_KEY")):
    pytest.skip("Supabase credentials not set; skipping integration tests",
                allow_module_level=True)
    
store = MemoryStore(use_supabase=True)

project_id = "e1d9044d-593d-45b4-9028-15ebecb20663"

# Create a proposal
saved = store.save_edit_proposal(
    project_id=project_id,
    user_path="src/example.py",
    original_hash="test_hash",
    new_content="print('Updated')\n",
    diff="Test diff",
)

proposal_id = saved["id"]

# Test rejection
rejected = store.update_edit_proposal_status(
    proposal_id, "rejected"
)
assert rejected["status"] == "rejected"
print("Rejection passed")

# Test that an already rejected proposal cannot be updated
result = store.update_edit_proposal_status(
    proposal_id, "applied"
)
assert result is None
print("Pending-only protection passed")

# Create another proposal for applied status
saved2 = store.save_edit_proposal(
    project_id=project_id,
    user_path="src/example.py",
    original_hash="test_hash",
    new_content="print('Applied')\n",
    diff="Test diff",
)

applied = store.update_edit_proposal_status(
    saved2["id"], "applied"
)
assert applied["status"] == "applied"
assert applied["applied_at"] is not None
print("Applied status passed")

# Create another proposal for failed status
saved3 = store.save_edit_proposal(
    project_id=project_id,
    user_path="src/example.py",
    original_hash="test_hash",
    new_content="print('Failed')\n",
    diff="Test diff",
)

failed = store.update_edit_proposal_status(
    saved3["id"], "failed"
)
assert failed["status"] == "failed"
assert failed["applied_at"] is None
print("Failed status passed")

print("\nAll proposal status tests passed!")

def test_propose_edit():
    from pathlib import Path
    from memora.tools.tools import propose_edit, get_service

    test_root = Path("temp_memora_test").resolve()
    test_root.mkdir(exist_ok=True)

    file_path = test_root / "example.py"
    original_content = "def greet():\n    print('Hello')\n"
    file_path.write_text(original_content, encoding="utf-8")

    projects = get_service().store.list_projects()
    assert projects, "No Supabase projects found."
    project_id = projects[0]["id"]

    result = propose_edit.invoke(
        {
            "user_path": "example.py",
            "old_text": "print('Hello')",
            "new_text": "print('Hello Memora')",
        },
        config={
            "configurable": {
                "project_root": str(test_root),
                "project_id": project_id,
            }
        },
    )

    print("RESULT:", result)

    assert "proposal_id" in result
    assert result["status"] == "pending"

    # Original file must remain unchanged
    assert file_path.read_text(encoding="utf-8") == original_content

    # Supabase must contain the complete updated file
    proposal = get_service().store.get_edit_proposal(result["proposal_id"])

    assert proposal["new_content"] == (
        "def greet():\n    print('Hello Memora')\n"
    )
    assert proposal["original_hash"] is not None
    assert proposal["diff"] == result["diff"]

    print("All propose_edit checks passed!")