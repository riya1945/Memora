import json

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
import os
from memora.tools.tools import (
    search_memory,
    save_memory,
    list_categories,
    read_project_file,
    propose_edit,
    run_project_tests,
    inspect_git_changes,
    open_project_file,
    update_memory
)
from memora.context.budget import ContextBudget
from memora.context.tokenizer import TokenCounter
from memora.context.manager import ContextManager
from memora.tools.tools import service
import re
from langgraph.errors import GraphRecursionError
from langgraph.graph import StateGraph, MessagesState, START
from langgraph.prebuilt import ToolNode, tools_condition

from langchain_ollama import ChatOllama


context_budget = ContextBudget(
    maximum=4096,
    reserved=512
)

token_counter = TokenCounter()

context_manager = ContextManager(
    budget=context_budget,
    token_counter=token_counter,
    retriever=service.retriever
)

llm = ChatOllama(
    model=os.getenv("MEMORA_LLM_MODEL", "qwen3:8b"),temperature=0,num_ctx=4096,reasoning=False
)

everyday_tools = [
    search_memory,
    save_memory,
    update_memory,
    list_categories,
]

code_tools = [
    search_memory,
    list_categories,
    read_project_file,
    propose_edit,
    run_project_tests,
    inspect_git_changes,
    open_project_file,
]
def build_graph(available_tools):

    tool_node = ToolNode(available_tools)
    llm_with_tools = llm.bind_tools(available_tools)

    def call_model(state: MessagesState):
        response = llm_with_tools.invoke(state["messages"])

        print("TOOL CALLS:", response.tool_calls)
        print("OLLAMA METADATA:", response.response_metadata)

        return {"messages": [response]}

    stategraph = StateGraph(MessagesState)

    stategraph.add_node("model", call_model)
    stategraph.add_node("tools", tool_node)

    stategraph.add_edge(START, "model")
    stategraph.add_conditional_edges("model", tools_condition)
    stategraph.add_edge("tools", "model")

    return stategraph.compile()


everyday_graph = build_graph(everyday_tools)
code_graph = build_graph(code_tools)

tool_map = {
    "search_memory": search_memory,
    "save_memory": save_memory,
    "list_categories":list_categories,
    "inspect_git_changes": inspect_git_changes,
    "read_project_file": read_project_file,
"propose_edit": propose_edit,
"run_project_tests": run_project_tests,
"open_project_file": open_project_file
}
def run_agent(
    user_input,
    mode="everyday",
    project_root: str | None = None,
    project_id: str | None = None
):
    if mode == "code":
        category = "codebase"
        exclude_category = None
        active_graph = code_graph
    else:
        category = None
        exclude_category = "codebase"
        active_graph = everyday_graph

    is_edit_request = any(
        phrase in user_input.lower()
        for phrase in [
            "change ",
            "rename ",
            "replace ",
            "modify ",
            "edit ",
            "add ",
            "remove ",
            "delete ",
            "refactor ",
        ]
    )

    if mode == "code" and is_edit_request:
        formatted_context = ""
    else:
        selected_context = context_manager.select_context(
            user_input,
            category=category,
            exclude_category=exclude_category
        )
        formatted_context = context_manager.format_context(selected_context)

    if formatted_context:
        prompt = f"""
{formatted_context}

Current user request:
{user_input}
"""
    else:
        prompt = user_input

    if "qwen3" in getattr(llm, "model", "").lower():
        prompt = prompt + "\n\n/no_think"

    user_message = HumanMessage(content=prompt)

    try:
        content = active_graph.invoke(
            {"messages": [user_message]},
            config={
                "recursion_limit": 12,
                "configurable": {
                    "project_root": project_root,
                    "project_id": project_id,
                },
            },
        )
    except GraphRecursionError:
        return {
            "messages": [
                AIMessage(
                    content="I could not complete the request within the step limit because tool calls kept failing. Please verify the file path or try again."
                )
            ]
        }

    return content

def read_file_for_edit(user_path: str, project_root: str):
    from memora.codespace import read_complete_file

    try:
        content = read_complete_file(project_root, user_path)
        return content
    except (ValueError, OSError) as e:
        return {"error": str(e)}
    

def generate_edit(user_request: str, file_content: str):
    prompt = f"""
You are a code editing assistant.

The user wants this change:
{user_request}

Here is the complete file content:

<file>
{file_content}
</file>

Identify the exact text to replace and its replacement.

Rules:
- old_text must be copied exactly from the file.
- Use actual newline characters inside JSON string values, not literal backslash-n sequences.
- Escape newline characters correctly according to JSON syntax.
- Do not double-escape newline characters.
- new_text must contain the complete replacement.
- Do not modify unrelated code.
- If the requested change is unclear, return an error.
- Return ONLY valid JSON in this format:

{{
    "old_text": "exact existing text",
    "new_text": "replacement text"
}}
"""

    response = llm.invoke([HumanMessage(content=prompt)])
    output = response.content.split("</think>")[-1].strip()

    # Remove Markdown JSON fences if the model adds them.
    if output.startswith("```"):
        output = output.split("\n", 1)[-1]
        output = output.rsplit("```", 1)[0].strip()

    try:
        edit = json.loads(output)
    except json.JSONDecodeError:
        return {"error": "The model returned invalid JSON."}

    if not isinstance(edit, dict):
        return {"error": "The model response must be a JSON object."}

    old_text = edit.get("old_text")
    new_text = edit.get("new_text")

    if not isinstance(old_text, str) or not old_text.strip():
        return {"error": "The replacement's old_text is missing or empty."}

    if not isinstance(new_text, str) or not new_text.strip():
        return {"error": "The replacement's new_text is missing or empty."}
    old_text = old_text.replace("\\n", "\n")
    new_text = new_text.replace("\\n", "\n")

    match_count = file_content.count(old_text)

    print("GENERATED OLD TEXT:", repr(old_text))
    print("MATCH COUNT:", match_count)
    print("ACTUAL FILE CONTENT:", repr(file_content))

    if match_count != 1:
        return {"error": "The old_text must match exactly once in the file."}

    if old_text == new_text:
        return {"error": "The proposed replacement makes no changes."}

    return {
        "old_text": old_text,
        "new_text": new_text
    }

def validate_edit_scope(user_request: str, edit: dict):
    rename_match = re.search(
        r"\brename\s+([A-Za-z_]\w*)\s+to\s+([A-Za-z_]\w*)",
        user_request,
        re.IGNORECASE
    )

    # This validation specifically handles function/identifier renames.
    if not rename_match:
        return None

    old_name, new_name = rename_match.groups()

    old_text = edit["old_text"]
    new_text = edit["new_text"]

    expected_new_text = old_text.replace(old_name, new_name)

    if old_name not in old_text:
        return "The original text does not contain the function name being renamed."

    if expected_new_text != new_text:
        return (
            "The proposed edit changes more than the requested rename. "
            "Parameters and function body must remain unchanged."
        )

    return None
 