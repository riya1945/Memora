from fastapi import FastAPI,BackgroundTasks,HTTPException
from pydantic import BaseModel
from memora.tools.tools import service, propose_edit
from memora.codespace import index_project,apply_edit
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

app=FastAPI()

class Indexin(BaseModel):
    root:str
    name:str
class ApplyEditIn(BaseModel):
    project_id:str
    user_path:str
    new_content:str
    expected_old_hash: str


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

def extract_file_path(message: str):
    pattern = r'(?<![\w])[\w./\\-]+\.(?:py|js|ts|tsx|jsx|java|cpp|c|go|rs|html|css|json|md|txt)\b'
    match = re.search(pattern, message, re.IGNORECASE)
    return match.group(0) if match else None    

@app.post("/agent")
def agent(body: AgentIn):
    request_started_at = datetime.now(timezone.utc)
    root_path = None
    is_edit_request = (
        body.mode == "code"
        and any(
            phrase in body.message.lower()
            for phrase in [
                "change ",
                "rename ",
                "replace ",
                "modify ",
                "edit ",
                "refactor ",
                "add ",
                "remove ",
                "delete ",
            ]
        )
    )

    if body.mode == "code":
        if not body.project_id:
            raise HTTPException(status_code=400, detail="Project ID is required")

        project = service.store.get_project(body.project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")

        name = project["name"]
        root_path = project.get("root_path")
        if not root_path:
            raise HTTPException(
                status_code=400,
                detail="Project has no stored root. Re-run /index.",
            )

        text = (
    f"You are working on the codebase of project {name}.\n"
    "Follow these rules strictly:\n"
    "- For codebase questions, use search_memory with category='codebase'.\n"
    "- For code edit requests, do not use search_memory or list_categories.\n"
    "- Never determine whether a file exists based on retrieved memories.\n"
    "- For an edit request, always call read_project_file using the exact path "
    "provided by the user.\n"
    "- If read_project_file confirms the file exists, identify the exact "
    "existing text and call propose_edit with the replacement.\n"
    "- If the file cannot be read, report the actual tool error. "
    "Do not suggest a different file without confirmation.\n"
    "- Never apply edits directly.\n\n"
    f"User request:\n{body.message}"
)
    else:
        text = body.message

    start = time.perf_counter()

    if is_edit_request:
        user_path = extract_file_path(body.message)

        if not user_path:
            raise HTTPException(
                status_code=400,
                detail="Please include the exact file path in your edit request."
            )

        file_content = read_file_for_edit(user_path, root_path)

        if isinstance(file_content, dict) and "error" in file_content:
            raise HTTPException(status_code=400, detail=file_content["error"])

        edit = generate_edit(body.message, file_content)
        scope_error = validate_edit_scope(body.message, edit)

        if scope_error:
            raise HTTPException(status_code=400, detail=scope_error)

        if "error" in edit:
            raise HTTPException(status_code=400, detail=edit["error"])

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
            raise HTTPException(
                status_code=400,
                detail=proposal_result["error"]
            )

        message = "I've prepared an edit proposal. Review the diff before approving it."

    else:
        result = run_agent(
            text,
            mode=body.mode,
            project_root=root_path,
            project_id=body.project_id,
        )

        message = result["messages"][-1].content.split("</think>")[-1].strip()

    elapsed = round(time.perf_counter() - start, 2)

    proposals = []
    if body.mode == "code":
        proposals = service.store.list_pending_proposals(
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
        "elapsed": elapsed,
    }

    

@app.post("/index")
def index(body:Indexin, background_tasks:BackgroundTasks):
    background_tasks.add_task(index_project,body.root,body.name)
    return {"status": "started", "project": body.name}

@app.get("/projects")
def projects():
    return service.store.list_projects()

@app.post("/memories")
def memories(body:MemoryIn):
    memory=service.save_memory(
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
    return {"status":"ok"}


@app.get("/search")
def search(q:str,category:str | None=None, k:int=5):
    results=service.retriever.search(q,k,category)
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
    return [{"category": c} for c in service.store.list_categories()]

@app.post("/apply_edit")
def apply_edit_endpoint(body:ApplyEditIn):
    project = service.store.get_project(body.project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    root_path = project["root_path"]
    result=apply_edit(root_path,body.user_path,body.new_content,body.expected_old_hash)
    return {"result": result}

@app.post("/proposals/{proposal_id}/approve")
def approve(proposal_id: UUID):
    proposal=service.store.get_edit_proposal(proposal_id)
    if not proposal:
        raise HTTPException(404,"Proposal not found")
    if proposal["status"]!="pending":
        raise HTTPException(409,"Proposal is not pending")
    project_root=service.store.get_project_root(project_id=proposal["project_id"])
    if not project_root:
        raise HTTPException(400, "Project has no stored root")
    edit=apply_edit(project_root,proposal["user_path"],proposal["new_content"],proposal["original_hash"])
    if edit.startswith("Successfully"):
        service.store.update_edit_proposal_status(proposal_id,"applied")
        return {"status":"applied","message":edit}
    else:
        raise HTTPException(409,edit)

@app.post("/proposals/{proposal_id}/reject")
def reject(proposal_id:UUID):
    proposal = service.store.get_edit_proposal(proposal_id)
    if not proposal:
        raise HTTPException(404, "Proposal not found")
    if proposal["status"] != "pending":
        raise HTTPException(409, "Proposal is not pending")

    updated = service.store.update_edit_proposal_status(proposal_id, "rejected")
    if not updated:
        raise HTTPException(409, "Proposal is not pending")

    return {"status": "rejected"}

app.mount("/", StaticFiles(directory="static", html=True), name="static")