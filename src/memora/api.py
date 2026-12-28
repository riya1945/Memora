from fastapi import FastAPI,BackgroundTasks,HTTPException
from pydantic import BaseModel
from memora.tools.tools import get_service, propose_edit
from memora.codespace import index_project,apply_edit,read_file,extract_function_source,get_project_function_names,build_code_context_with_sources
from memora.agent.agent import (
    run_agent,
    read_file_for_edit,
    generate_edit,
    llm,
    validate_edit_scope
)
from fastapi.staticfiles import StaticFiles
from datetime import datetime, timezone
from uuid import UUID
import time
import re 
import os
from pathlib import Path

app=FastAPI()

class Indexin(BaseModel):
    root:str
    name:str



class AgentIn(BaseModel):
    message: str
    mode: str = "everyday"
    project_id: str | None = None

class MemoryIn(BaseModel):
    content: str
    importance: float = 0.9
    relevance: float = 0.9
    confidence: float = 0.9
    category: str | None = None

_EDIT_VERB_PATTERN = re.compile(
    r"\b(change|changed|rename|renamed|replace|replaced|modify|modified|edit|edited|editing|refactor|refactored|add|added|remove|removed|delete|deleted)\b"
)

_NEGATION_PREFIX_PATTERN = re.compile(
    r"(?:"
    r"\b(?:do\s+not|don['’]?t|dont|did\s+not|didn['’]?t|never|without|not\s+to|should\s+not|shouldn['’]?t|must\s+not|mustn['’]?t|cannot|can['’]?t|not)\b(?:\s+\w+){0,3}"
    r"|\bno\b(?:\s+\w+){0,5}"
    r")\s*$"
)

ACTION_PATTERNS = [
    r"\b(run|execute|start)\b.*\b(tests?|pytest)\b",
    r"\b(show|inspect|check|list|what)\b.*\b(git|diff|uncommitted|changes)\b",
    r"\bopen\b.*\b(file|in vscode|in vs code)\b",
    r"\blist\b.*\bcategories\b",
]


def get_allowed_roots() -> list[Path]:
    """Folders that projects may be indexed from, set in MEMORA_ALLOWED_ROOTS.
    Several folders are separated by ';' on Windows (':' on Mac/Linux)."""
    raw = os.getenv("MEMORA_ALLOWED_ROOTS", "")
    return [Path(p).resolve() for p in raw.split(os.pathsep) if p.strip()]


def is_allowed_root(root: str) -> bool:
    try:
        candidate = Path(root).resolve(strict=True)
    except (OSError, RuntimeError):
        return False  # path doesn't exist or can't be resolved
    if not candidate.is_dir():
        return False
    return any(candidate.is_relative_to(allowed) for allowed in get_allowed_roots())

def needs_tools(message: str) -> bool:
    m = message.lower()
    return any(re.search(p, m) for p in ACTION_PATTERNS)

def looks_like_fake_call(text: str) -> bool:
    t = text.strip()
    return t.startswith("{") and '"name"' in t

EXPLAIN_PROMPT = (
    "You are explaining code from the source provided below.\n"
    "Answer in plain prose. Quote only short snippets.\n"
    "Use only the provided source. If the answer is not in it, say you could not find it.\n"
    "Be specific: name the exact checks, values, conditions and function calls that appear in the code.\n"
    "Only describe steps the code actually performs for this request. "
    "Ignore included functions that are not part of the flow the user asked about.\n"
    "Do not output JSON or function calls.\n"
)
def extract_file_path(message: str):
    pattern = r'(?<![\w])[\w./\\-]+\.(?:py|js|ts|tsx|jsx|java|cpp|c|go|rs|html|css|json|md|txt)\b'
    match = re.search(pattern, message, re.IGNORECASE)
    return match.group(0) if match else None


def is_edit_intent(message: str, mode: str) -> bool:
    """Return True only when a code-mode message contains an un-negated edit verb and a file path."""
    if mode != "code" or extract_file_path(message) is None:
        return False

    for clause in re.split(r"[.!?;,\n]+", message.lower()):
        for match in _EDIT_VERB_PATTERN.finditer(clause):
            prefix = clause[: match.start()]
            if not _NEGATION_PREFIX_PATTERN.search(prefix):
                return True

    return False

def extract_mentioned_function_names(answer: str):
    names = set(
        re.findall(
            r"\b(?:function|method)\s+`([A-Za-z_]\w*)`",
            answer,
            re.IGNORECASE
        )
    )

    names.update(
        re.findall(
            r"`([A-Za-z_]\w*)`\s+(?:function|method)\b",
            answer,
            re.IGNORECASE
        )
    )

    return names

@app.post("/agent")
def agent(body: AgentIn):
    request_started_at = datetime.now(timezone.utc)
    root_path = None
    name = None
    system_prompt = None
    text = body.message
    no_evidence = False
    created_proposal = None
    sources = []

    is_edit_request = is_edit_intent(body.message, body.mode)

    # Everyday mode always keeps its tools. In Code mode, tools are only used
    # for actions (tests, git, open file); explaining code is tool-free.
    use_tools = body.mode != "code" or needs_tools(body.message)

    if body.mode == "code":
        if not body.project_id:
            raise HTTPException(status_code=400, detail="Project ID is required")

        project = get_service().store.get_project(body.project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")

        name = project["name"]
        root_path = project.get("root_path")

        if not root_path:
            raise HTTPException(
                status_code=400,
                detail="Project has no stored root. Re-run /index."
            )

    if body.mode == "code" and not is_edit_request:
        if use_tools:
            # Action request (tests, git, open file): no retrieved code, so the
            # model cannot copy function names from it.
            system_prompt = (
                f"You are a coding assistant for project {name}. "
                "Call the one listed tool that performs the user's request. "
                "Do not invent tool names."
            )
            text = body.message
        else:
            search_context, sources = build_code_context_with_sources(root_path, body.message)
            no_evidence = not (
                "--- FUNCTION:" in search_context or "--- FILE:" in search_context
            )
            system_prompt = (
                f"You are working on the codebase of project {name}.\n"
                + EXPLAIN_PROMPT
            )
            text = f"{search_context}\nUSER REQUEST:\n{body.message}"

    start = time.perf_counter()

    if is_edit_request:
        user_path = extract_file_path(body.message)

        file_content = read_file_for_edit(user_path, root_path)

        if isinstance(file_content, dict) and "error" in file_content:
            raise HTTPException(status_code=400, detail=file_content["error"])

        edit = generate_edit(body.message, file_content)

        if "error" in edit:
            raise HTTPException(status_code=400, detail=edit["error"])

        scope_error = validate_edit_scope(body.message, edit)
        if scope_error:
            raise HTTPException(status_code=400, detail=scope_error)

        proposal_result = propose_edit.invoke(
            {
                "user_path": user_path,
                "old_text": edit["old_text"],
                "new_text": edit["new_text"],
            },
            config={
                "configurable": {
                    "project_root": root_path,
                    "project_id": body.project_id,
                }
            },
        )

        if isinstance(proposal_result, dict) and proposal_result.get("error"):
            raise HTTPException(status_code=400, detail=proposal_result["error"])
        created_proposal = {
            "id": proposal_result["proposal_id"],
            "user_path": user_path,
            "diff": proposal_result.get("diff", ""),
            "status": proposal_result.get("status", "pending"),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        message = (
            "I've prepared an edit proposal. "
            "Review the diff before approving it."
        )

    elif no_evidence:
        sources = []
        message = (
            "I couldn't find anything in this project related to that question, "
            "so I can't answer it from the code."
        )

    else:
        result = run_agent(
            text,
            mode=body.mode,
            project_root=root_path,
            project_id=body.project_id,
            system_prompt=system_prompt,
            use_tools=use_tools,
        )

        last_message = result["messages"][-1]

        print("FINAL MESSAGE TYPE:", type(last_message).__name__)
        print("FINAL MESSAGE CONTENT:", repr(last_message.content))
        print("FINAL MESSAGE TOOL CALLS:", getattr(last_message, "tool_calls", None))

        message = last_message.content.split("</think>")[-1].strip()

        if looks_like_fake_call(message):
            message = (
                "I couldn't produce an answer for that. "
                "Try rephrasing, or ask about a specific function."
            )

        if body.mode == "code":
            function_names = get_project_function_names(root_path)
            mentioned_functions = extract_mentioned_function_names(message)

            unverified_functions = mentioned_functions - function_names

            if unverified_functions:
                warning = ", ".join(sorted(unverified_functions))
                message += (
                    f"\n\n**Verification warning:** "
                    f"I couldn't verify these function names in the project: {warning}."
                )

            print("PROJECT FUNCTION COUNT:", len(function_names), flush=True)
            print("MENTIONED FUNCTIONS:", mentioned_functions, flush=True)
            print("UNVERIFIED FUNCTIONS:", unverified_functions, flush=True)

    elapsed = round(time.perf_counter() - start, 2)

    proposals = []



    if created_proposal is not None:
        proposals = [created_proposal]
    elif body.mode == "code":
        proposals = get_service().store.list_pending_proposals(
            body.project_id,
            created_after=request_started_at,
        )

    proposal_data = [
        {
            "id": p["id"],
            "user_path": p["user_path"],
            "diff": p["diff"],
            "status": p["status"],
            "created_at": p["created_at"],
        }
        for p in proposals
    ]

    return {
        "answer": message,
        "proposals": proposal_data,
        "sources": sources,
        "elapsed": elapsed,
    }



@app.post("/index")
def index(body: Indexin, background_tasks: BackgroundTasks):
    if not is_allowed_root(body.root):
        raise HTTPException(
            status_code=403,
            detail="Folder is not inside an allowed project root. Set MEMORA_ALLOWED_ROOTS.",
        )
    background_tasks.add_task(index_project, body.root, body.name)
    return {"status": "started", "project": body.name}

@app.get("/projects")
def projects():
    return get_service().store.list_projects()

@app.post("/memories")
def memories(body:MemoryIn):
    memory=get_service().save_memory(
    content=body.content,
    importance=body.importance,
    relevance=body.relevance,
    confidence=body.confidence,
    category=body.category,
)
    if memory is None:
        return {"response":"the results are not saved"}
    return {
    "id": str(memory.id),
    "content": memory.content,
    "status": memory.status,
    "category": memory.category,
}  

@app.get("/health")
def health():
    return {
        "status": "ok",
        "provider": os.getenv("MEMORA_LLM_PROVIDER", "ollama"),
        "model": os.getenv("MEMORA_LLM_MODEL", "qwen3:4b"),
    }


@app.get("/search")
def search(q:str,category:str | None=None, k:int=5):
    results=get_service().retriever.search(q,k,category)
    return [
            {
                "id": doc.metadata["id"],
                "content": doc.page_content,
                "created_at": doc.metadata["created_at"],
                "score": float(score),
                "category": doc.metadata["category"]
            }
            for doc, score in results
        ]

@app.get("/categories")
def categories():
    return [{"category": c} for c in get_service().store.list_categories()]



@app.post("/proposals/{proposal_id}/approve")
def approve(proposal_id: UUID):
    proposal=get_service().store.get_edit_proposal(proposal_id)
    if not proposal:
        raise HTTPException(404,"Proposal not found")
    if proposal["status"]!="pending":
        raise HTTPException(409,"Proposal is not pending")
    project_root=get_service().store.get_project_root(project_id=proposal["project_id"])
    if not project_root:
        raise HTTPException(400, "Project has no stored root")
    edit=apply_edit(project_root,proposal["user_path"],proposal["new_content"],proposal["original_hash"])
    if edit.startswith("Successfully"):
        get_service().store.update_edit_proposal_status(proposal_id,"applied")
        return {"status":"applied","message":edit}
    else:
        raise HTTPException(409,edit)

@app.post("/proposals/{proposal_id}/reject")
def reject(proposal_id:UUID):
    proposal = get_service().store.get_edit_proposal(proposal_id)
    if not proposal:
        raise HTTPException(404, "Proposal not found")
    if proposal["status"] != "pending":
        raise HTTPException(409, "Proposal is not pending")

    updated = get_service().store.update_edit_proposal_status(proposal_id, "rejected")
    if not updated:
        raise HTTPException(409, "Proposal is not pending")

    return {"status": "rejected"}

app.mount("/", StaticFiles(directory="static", html=True), name="static")