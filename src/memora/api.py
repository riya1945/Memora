from fastapi import FastAPI,BackgroundTasks,HTTPException
from pydantic import BaseModel
from memora.tools.tools import service, propose_edit
from memora.codespace import index_project,apply_edit,read_file,extract_function_source,get_project_function_names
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

_EDIT_VERB_PATTERN = re.compile(
    r"\b(change|changed|rename|renamed|replace|replaced|modify|modified|edit|edited|editing|refactor|refactored|add|added|remove|removed|delete|deleted)\b"
)

_NEGATION_PREFIX_PATTERN = re.compile(
    r"(?:"
    r"\b(?:do\s+not|don['’]?t|dont|did\s+not|didn['’]?t|never|without|not\s+to|should\s+not|shouldn['’]?t|must\s+not|mustn['’]?t|cannot|can['’]?t|not)\b(?:\s+\w+){0,3}"
    r"|\bno\b(?:\s+\w+){0,5}"
    r")\s*$"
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

    is_edit_request = is_edit_intent(body.message, body.mode)

    if body.mode == "code":
        if not body.project_id:
            raise HTTPException(
                status_code=400,
                detail="Project ID is required"
            )

        project = service.store.get_project(body.project_id)
        if not project:
            raise HTTPException(
                status_code=404,
                detail="Project not found"
            )

        name = project["name"]
        root_path = project.get("root_path")

        if not root_path:
            raise HTTPException(
                status_code=400,
                detail="Project has no stored root. Re-run /index."
            )

    # Build the prompt
    if body.mode == "code" and not is_edit_request:
        from memora.codespace import search_project_code
        search_started = time.perf_counter()

        results = search_project_code(
            root_path,
            body.message,
            max_results=8
        )
        print(
    "PROJECT SEARCH TIME:",
    round(time.perf_counter() - search_started, 2),
    "seconds",
    flush=True
)
        relevant_files = list(dict.fromkeys(
            item["file"]
            for item in results
            if isinstance(item, dict) and "file" in item
        ))
        print("SEARCHED FILES:", relevant_files, flush=True)

        file_contents = []
        remaining_chars = 8000
        max_files = 2
        exact_matches = [
    (item["file"], function_name)
    for item in results
    if isinstance(item, dict)
    for function_name in item.get("matched_functions", [])

]
        for file_path, function_name in exact_matches:
            extracted = extract_function_source(root_path, file_path, function_name)

            for item in extracted:
                source = item["actual_source_code"]
                section = f"\n--- FUNCTION: {file_path} | {function_name} ---\n{source}\n"
                if len(section) > remaining_chars:
                     continue
                remaining_chars -= len(section)
                file_contents.append(section)
                

        for file_path in relevant_files[:max_files]:
            if any(matched_file == file_path for matched_file, _ in exact_matches):
                continue
            if remaining_chars <= 0:
                break

            content = read_file(
                root_path,
                file_path,
                max_chars=remaining_chars
            )

            if not isinstance(content, str):
                content = str(content)

            truncated = len(content) >= remaining_chars

            if truncated:
                content = (
                    content[:remaining_chars]
                    + "\n[FILE CONTENT TRUNCATED]"
                )

            section = f"\n--- FILE: {file_path} ---\n{content}\n"
            file_contents.append(section)

            remaining_chars -= len(section)
        print(
    "INJECTED CONTEXT CHARS:",
    sum(len(content) for content in file_contents),
    flush=True
)    
        compact_results = [
            {
                "file": item["file"],
                "score": item["score"],
                "matching_lines": item["matching_lines"],
                "matched_functions": item.get("matched_functions", [])
            }
            for item in results
            if isinstance(item, dict) and "file" in item
        ]

        search_context = (
            f"PROJECT SEARCH RESULTS:\n{compact_results}\n"
            f"\nRELEVANT FILE CONTENTS:\n{''.join(file_contents)}"
        )

        system_prompt = (
            f"You are working on the codebase of project {name}.\n\n"

            "YOUR ROLE:\n"
            "Investigate actual project code before answering implementation questions.\n\n"

            "SOURCE-GROUNDED INVESTIGATION RULES:\n"
            "1. Treat retrieved file contents as the source of truth for current implementation details.\n"
            "2. Only describe behavior supported by retrieved source code.\n"
            "3. Never invent code snippets, credentials, variable values, function implementations, or file paths.\n"
            "4. Only quote code snippets that appear verbatim in retrieved file contents.\n"
            "5. Distinguish between a function being defined, imported, called, and actually executed.\n"
            "6. Explain relationships between files only when supported by retrieved code.\n"
            "7. Distinguish verified facts from reasonable inferences.\n"
            "8. If evidence is insufficient, explicitly state what could not be verified.\n"
            "9. Never claim to have inspected a file whose contents were not provided.\n"
            "10. Mention exact file paths and function names when relevant.\n"
            "11. Use additional tools only when genuinely necessary.\n"
            "12. Use search_memory only for historical project context, not as proof of current code.\n\n"
           "13. When explaining where a function is called or how its result is used, inspect the relevant caller file using read_project_file if its contents are not already available. Never infer call sites from function names, search results, or memory summaries alone.\n"
           "14. When explaining environment variables, verify the exact variable names used by each function. Do not attribute variables from one function to another, even when those functions are closely related.\n\n"

            "15. Distinguish client creation, authentication, client storage, and subsequent database operations. Do not describe them as the same step.\n"
            "16. Distinguish values passed in LangGraph configuration from values actually retrieved and used by individual tools.\n"
            "17. Inspect each tool's implementation before claiming it requires or uses a configuration value. Never assume every tool uses every configurable value.\n"
            "18. If retrieved source content is incomplete or truncated, do not reconstruct missing code or claim it was verified. Explicitly state the limitation.\n\n"

            "CODE EDITING RULES:\n"
            "1. Only make changes when the user explicitly requests them.\n"
            "2. For explicit edit requests, use the existing safe proposal workflow.\n"
            "3. Never apply edits directly.\n"
            "4. Do not modify files for investigation or explanation requests.\n"

            "MANDATORY API-TO-AGENT INVESTIGATION:\n"
"For questions tracing a request through the application, you MUST read "
"src/memora/api.py and src/memora/agent/agent.py using read_project_file. "
"Read both files before answering. Do not stop after reading only one file. "
"Explain the actual functions and calls found in both files.\n"
        )

        text = (
            f"{search_context}\n"
            f"USER REQUEST:\n{body.message}"
        )

    else:
        text = body.message

    start = time.perf_counter()

    if is_edit_request:
        user_path = extract_file_path(body.message)

        file_content = read_file_for_edit(user_path, root_path)

        if isinstance(file_content, dict) and "error" in file_content:
            raise HTTPException(
                status_code=400,
                detail=file_content["error"]
            )

        edit = generate_edit(body.message, file_content)

        if "error" in edit:
            raise HTTPException(
                status_code=400,
                detail=edit["error"]
            )

        scope_error = validate_edit_scope(body.message, edit)
        if scope_error:
            raise HTTPException(
                status_code=400,
                detail=scope_error
            )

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
            system_prompt=system_prompt
        )

        # message = (
        #     result["messages"][-1]
        #     .content.split("</think>")[-1]
        #     .strip()
        # )
        last_message = result["messages"][-1]

        print("FINAL MESSAGE TYPE:", type(last_message).__name__)
        print("FINAL MESSAGE CONTENT:", repr(last_message.content))
        print("FINAL MESSAGE TOOL CALLS:", getattr(last_message, "tool_calls", None))

        message = (
    last_message.content.split("</think>")[-1].strip()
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