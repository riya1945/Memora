from uuid import UUID
import ast
from langchain_core.tools import tool
from langchain_core.runnables import RunnableConfig
from memora.memory.service import MemoryService
from memora.memory.store import MemoryStore


_service: MemoryService | None = None

def get_service() -> MemoryService:
    global _service
    if _service is None:
        store = MemoryStore(use_supabase=True)
        _service = MemoryService(store) # build the real Supabase-backed service here
    return _service

def set_service(new_service: MemoryService) -> None:
    """Used by tests to swap in a local/fake service."""
    global _service
    
    _service = new_service



experiments = {
    1: {"model": "Random Forest", "accuracy": 91},
    2: {"model": "XGBoost", "accuracy": 94},
    3: {"model": "Neural Network", "accuracy": 89},
}


@tool
def search_project(query: str):
    """Search experimental results and project performance information."""
    return "XGBoost achieved the highest accuracy of 94%"


@tool
def get_experiment(experiment_id: int):
    """Return the respective experiment based on the experiment id."""
    return experiments.get(experiment_id, {"error": "Experiment not found"})


@tool
def search_memory(query: str, category: str | None = None, k: int = 5):
    """Search stored memories for information relevant to the user's question.

Use this tool to recall historical project decisions, previously saved
information, and durable user context.

Do not use this tool as evidence of current source-code implementation.
For current code, use search_project_code_tool and read_project_file.

Use category only when the user asks about a specific type of stored memory.
Leave category unset for general memory searches.
"""

    k = max(1, min(int(k), 10))

    results = get_service().retriever.search(query, category=category, k=k)

    if category and not results:
        results = get_service().retriever.search(query, k=k)

    return [
        {
            "id": doc.metadata["id"],
            "content": doc.page_content,
            "created_at": doc.metadata["created_at"],
            "score": float(score),
        }
        for doc, score in results
    ]

@tool
def list_categories():
    """List available memory categories.
Use only when you need to discover a category before filtering a memory search."""
    return get_service().store.list_categories()

@tool
def save_memory(content: str):
    """Save durable information explicitly shared by the user.
Do not save temporary details or information that is already stored."""
    memory = get_service().save_memory(
        content,
        importance=0.9,
        relevance=0.9,
        confidence=0.9,
    )

    if memory is None:
        return {"status": "not_saved", "reason": "Memory policy chose to forget"}

    return {
        "id": str(memory.id),
        "content": memory.content,
        "status": memory.status,
    }


@tool
def update_memory(old_memory_id: str, new_memory_id: str):
    """Archive an old memory and activate its newer replacement."""
    try:
        old_id = UUID(old_memory_id)
        new_id = UUID(new_memory_id)
    except ValueError:
        return {"error": "Memory IDs must be valid UUIDs"}

    result = get_service().update_memory(old_id, new_id)

    if result is None:
        return {"error": "One or both memories were not found"}

    return {
        "status": result["status"],
        "old_memory_id": str(result["old_mem"].id),
        "new_memory_id": str(result["new_mem"].id),
    }

@tool
def read_project_file(user_path: str, config: RunnableConfig,start_line:int=1,end_line:int|None=None) -> str:
    """Read the actual contents of a source file from the selected project.

Use this after search_project_code_tool identifies relevant files.
You MUST read the relevant source files before explaining function
implementations, call relationships, execution flow, or configuration.

Provide the project-relative file path.
Do not invent file contents or infer implementation details from search snippets.

Optional line-range arguments:
- start_line: First line to read (1-based, defaults to 1).
- end_line: Last line to read (inclusive). Defaults to the end of the file.

When search results identify relevant line numbers, read the surrounding
section using start_line and end_line instead of reading the entire file.

Investigation guidance:
- Read each relevant file only when its contents are not already available in the conversation.
- Do not reread the same file without a specific reason.
- If you need a different part of a file, use start_line and end_line.
- For request-flow questions, inspect the relevant caller and callee files, not just the API file.
"""
    project_root=config.get("configurable", {}).get("project_root")
    if not isinstance(start_line, int) or isinstance(start_line, bool) or start_line < 1:
        return "start_line must be a positive integer."

    if end_line is not None:
        if not isinstance(end_line, int) or isinstance(end_line, bool) or end_line < 1:
            return "end_line must be a positive integer."
        if end_line < start_line:
            return "end_line cannot be before start_line."
    if not project_root:
        return "No project is currently selected."
    from memora.codespace import read_file  # to avoid circular import
    file=read_file(project_root,user_path,max_chars=None)
    if file.startswith(("Path is outside", "Path is blocked", "Output is not a file", "Could not")):
        return file
    lines = file.splitlines()
    selected_lines = lines[start_line - 1:end_line]
    result = "\n".join(selected_lines)

    return result

@tool
def propose_edit(
    user_path: str,
    old_text: str,
    new_text: str,
    config: RunnableConfig
):
    """Create a proposed code edit using an exact text replacement.

You MUST call read_project_file on user_path first to inspect the exact code before calling this tool.
Use only when the user requests a code change.
Provide the file path, exact existing text copied verbatim from the file, and replacement text.
Never apply the edit directly. The user must approve the proposal."""

    configurable = config.get("configurable", {})
    project_root = configurable.get("project_root")
    project_id = configurable.get("project_id")

    if not project_root or not project_id:
        return {"error": "No project is currently selected."}

    from memora.codespace import (
        read_complete_file,
        generate_diff,
        get_file_hash,
    )

    try:
        old_content = read_complete_file(project_root, user_path)
    except ValueError as e:
        return {"error": str(e)}

    errors = {
        "Path is outside the project",
        "Path is blocked",
        "Output is not a file",
        "Could not read the file",
        "Could not access the file",
    }

    if old_content in errors:
        return {"error": old_content}

    if not old_text:
        return {"error": "old_text cannot be empty."}
    match_count = old_content.count(old_text)
    print("EDIT PATH:", user_path)
    print("OLD TEXT:", repr(old_text))
    print("MATCH COUNT:", match_count)

    if match_count == 0:
        return {
            "error": (
                f"old_text was not found in '{user_path}'. "
                "Do not guess the code. Call read_project_file first to copy the exact existing text."
            )
        }

    if match_count > 1:
        return {
            "error": (
                f"old_text matched {match_count} times in '{user_path}'. "
                "Include more surrounding lines so it matches uniquely."
            )
        }

    new_content = old_content.replace(old_text, new_text, 1)
    if user_path.endswith(".py"):
        try:
            ast.parse(new_content)
        except SyntaxError as e:
            return {
            "error": f"This edit would leave a syntax error at line {e.lineno}. "
                     "Fix new_text and propose again."
        }
    expected_old_hash = get_file_hash(old_content)

    changes = generate_diff(
        user_path,
        old_content,
        new_content,
    )

    try:
        proposal = get_service().store.save_edit_proposal(
            project_id=project_id,
            user_path=user_path,
            original_hash=expected_old_hash,
            new_content=new_content,
            diff=changes,
        )
    except Exception as e:
        return {"error": f"Could not save proposal: {str(e)}"}

    return {
        "proposal_id": proposal["id"],
        "status": proposal["status"],
        "diff": proposal["diff"],
        "message": "Edit proposal created. Awaiting user approval.",
    }


@tool
def run_project_tests(config: RunnableConfig) -> str:
    """Run pytest in the currently selected project and return the results."""

    project_root = config.get("configurable", {}).get("project_root")

    if not project_root:
        return "No project is currently selected."

    from memora.codespace import run_tests

    result = run_tests(project_root)
    return str(result)

@tool
def inspect_git_changes(config: RunnableConfig) -> str:
    """Inspect staged and unstaged changes to tracked files."""

    project_root=config.get("configurable",{}).get("project_root")

    if not project_root:
        return "No project is currently selected."
    from memora.codespace import git_diff

    result=git_diff(project_root)
    return str(result)

@tool
def open_project_file(user_path: str, config: RunnableConfig) -> str:
    "open a project file from vscode"
    project_root=config.get("configurable",{}).get("project_root")
    if not project_root:
        return "No project is currently selected."
    from memora.codespace import open_vscode
    result=open_vscode(project_root,user_path)
    return str(result)

@tool
def search_project_code_tool(query: str, config: RunnableConfig):
    """Search the selected project for relevant source code.

Returns matching file paths and snippets, not necessarily complete implementations.

After searching:
- Use read_project_file to inspect relevant files.
- Inspect callers when tracing execution flow.
- Inspect definitions when explaining implementations.
- Do not treat search results alone as proof of complete behavior.
"""

    project_root = config.get("configurable", {}).get("project_root")

    if not project_root:
        return "No project is selected."

    from memora.codespace import search_project_code

    return search_project_code(project_root, query)