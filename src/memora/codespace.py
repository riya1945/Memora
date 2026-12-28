import os
from memora.tools.tools import get_service
from pathlib import Path
import ast
import sys
import re
import difflib
import subprocess
from dotenv import load_dotenv
import hashlib
import textwrap

load_dotenv()

SKIP_FILES = {"scratch_langgraph.py", "scratch_ollama.py", "test_supabase_connection.py"}
IGNORED_DIRS = {".venv", ".git", "__pycache__", "node_modules", ".pytest_cache","eval"}
SOURCE_EXTENSIONS = {".py"}
BLOCKED={".env",".git",".venv"}

def get_file_hash(content:str):
    converted_text=content.encode("utf-8")
    file_hash=hashlib.sha256(converted_text).hexdigest()
    return file_hash



def list_source_files(root: str) -> list[Path]:
    root_path = Path(root)
    found = []

    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames[:] = [
            d for d in dirnames
            if d not in IGNORED_DIRS and not d.endswith(".egg-info")
        ]
        for name in filenames:
            path = Path(dirpath) / name
            if path.suffix in SOURCE_EXTENSIONS:
                found.append(path.relative_to(root_path))

    return found


def parse_file(path: Path) -> dict:
    result = {
        "file": str(path),
        "functions": [],
        "classes": [],
        "imports": [],
    }

    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (SyntaxError, UnicodeDecodeError) as e:
        result["error"] = str(e)
        return result

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            result["functions"].append(node.name)
        elif isinstance(node, ast.ClassDef):
            result["classes"].append(node.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                result["imports"].append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module is not None:
                result["imports"].append(node.module)

    return result

def summarise_file(info: dict, description: str = "") -> str:
    if "error" in info:
        return f"{info['file']} could not be parsed: {info['error']}"

    parts = []

    if info["functions"]:
        parts.append("defines functions " + ", ".join(info["functions"]))
    if info["classes"]:
        parts.append("classes " + ", ".join(info["classes"]))
    if info["imports"]:
        parts.append("imports " + ", ".join(info["imports"]))

    if not parts:
        return f"{info['file']} is empty or has no functions, classes or imports."
    pieces = [info["file"]]
    if description:
        pieces.append(description)
    pieces.append("; ".join(parts) + ".")
    return " ".join(pieces)

def index_project(root: str, name: str) -> None:
    root_path = Path(root)
    project_id = get_service().store.get_or_create_project(name,root_path)

    existing = [
        mem for mem in get_service().store.list_memories(status="active")
        if mem.project_id == project_id
    ]

    for file in list_source_files(root):
        if file.name in SKIP_FILES or "context.py" in file.parts:
            continue
        info = parse_file(root_path / file)
        info["file"] = str(file)
        description = describe_file(root_path / file)
        summary = summarise_file(info, description=description)  

        # Re-scan: archive the old memory for this file
        for mem in existing:
            if mem.content.startswith(str(file) + " "):
                get_service().store.archive_memory(mem.id)

        saved = get_service().save_memory(
            summary,
            importance=0.9,
            relevance=0.9,
            confidence=0.9,
            project_id=project_id,
            category="codebase",
        )
        print(file, "->", "saved" if saved.status else "NOT saved")

def describe_file(path:Path)->str:
    try:
        source=path.read_text(encoding="utf-8")
        context=source[:3000]
    except(UnicodeDecodeError):
        return "Could not read the file"
    if not source.strip():
        return "Empty file"
    prompt = f"""Describe this Python file for someone searching a codebase.
Answer with exactly one sentence. Mention the file's role (for example: web API, database layer, tests, configuration) and its key topics.

But do not start with the file name
File name: {path.name}


Source:
{context}

Description:

/no_think"""
    response=get_service().classifier.invoke(prompt)
    return response.content.split("</think>")[-1].strip()

def safe_path(root:str,user_path:str)->Path:
    user_path = user_path.replace("\\", "/")
    root_path = Path(root).resolve()
    target = (root_path / user_path).resolve()

    if not target.is_relative_to(root_path):
        raise ValueError("Path is outside the project")

    rel = target.relative_to(root_path)
    if any(part in BLOCKED for part in rel.parts):
        raise ValueError("Path is blocked")

    return target

def read_complete_file(root: str, user_path: str) -> str:
    target = safe_path(root, user_path)   # raises ValueError if outside or blocked

    if not target.is_file():
        raise ValueError("Output is not a file")

    try:
        return target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ValueError("Could not read the file")
    except OSError:
        raise ValueError("Could not access the file")
    

def read_file(root: str, user_path: str, max_chars: int | None = 9500) -> str:
    if max_chars is not None and (
    not isinstance(max_chars, int) or isinstance(max_chars, bool)
):
        return "max_chars must be an integer."
    
    if max_chars is not None and max_chars<0:
        return "max_chars must be non-negative."
    try:
        path = safe_path(root, user_path)
    except ValueError as e:
        return str(e)

    if not path.is_file():
        return "Output is not a file"

    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "Could not read the file"
    except OSError:
       return "Could not access the file"

    if max_chars is not None and len(text) > max_chars:
        return text[:max_chars] + "\n...[truncated]"

    return text

def generate_diff(user_path:str,old_content:str,new_content:str)->str:
    diff=difflib.unified_diff(
    old_content.splitlines(keepends=True),
    new_content.splitlines(keepends=True),
    fromfile=f"a/{user_path}",
    tofile=f"b/{user_path}"
)
    changes="".join(diff)
    return changes

def apply_edit(
    root: str,
    user_path: str,
    new_content: str,
    expected_old_hash: str
):
    temp_path = None

    try:
        target = safe_path(root, user_path)

        if not target.is_file():
            return "File does not exist"

        content = target.read_text(encoding="utf-8")
        current_hash = get_file_hash(content)

        if current_hash != expected_old_hash:
            return "File has changed since the proposal. Please generate a new proposal."

        temp_path = target.with_name(target.name + ".tmp")

        temp_path.write_text(new_content, encoding="utf-8")
        temp_path.replace(target)

    except ValueError as e:
        return str(e)

    except (OSError, UnicodeDecodeError):
        return "Could not access the file"

    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()

    return f"Successfully updated {user_path}"

def run_tests(root:str):
    root_path=Path(root).resolve()
    if not root_path.is_dir():
        return "Invalid project directory"
    try:
        result = subprocess.run(
        [sys.executable, "-m", "pytest"],
        cwd=root_path,
        capture_output=True,
        text=True,
        timeout=120
)
    except subprocess.TimeoutExpired:
        return "Tests timed out after 120 seconds"
    except OSError:
        return "Could not execute tests"
    output = result.stdout[-10000:]
    errors = result.stderr[-5000:]  
    status = "passed" if result.returncode == 0 else "failed"
    return {
        "status":status,
        "output": output,
        "errors":errors
    }

def git_diff(root):
    root_path = Path(root).resolve()

    if not root_path.is_dir():
        return "Invalid project directory"
    try:
        result = subprocess.run(["git", "diff", "HEAD"], cwd=root_path, capture_output=True, text=True,timeout=30)
    except subprocess.TimeoutExpired:
        return "Git diff timed out after 30 seconds"  
    except OSError:
        return "Could not execute Git"  
    
    output=result.stdout
    if len(output)>10000:
        output=result.stdout[-10000:]+"\n...[truncated]"

    error=result.stderr
    if result.returncode !=0:
        return error or "Git diff failed"
    return {"output":output,"error":error}


def open_vscode(root:str,user_path:str):
    try:
        path=safe_path(root,user_path)
    except ValueError as e:
        return str(e)
        

    if not path.is_file():
        return "File does not exist"
    vscode_path = os.environ.get("VSCODE_EXECUTABLE")
    
    if not vscode_path:
        return "vscode cannot open"

    if not Path(vscode_path).is_file():
        return "check the environment file variable"
    try:
        result=subprocess.Popen([vscode_path,
    str(path)
])
    except FileNotFoundError:
        return "Could not launch VS Code using the configured VSCODE_EXECUTABLE path."
        
    return f"Opened {user_path} in VScode"

def _extract_query_function_names(query: str) -> list[str]:
    """Extract likely code/function identifiers from a query without treating plain English words as functions."""
    candidates: list[str] = []
    candidates.extend(re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)(?:\(\))?`", query))
    candidates.extend(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", query))

    for token in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", query):
        if (
            "_" in token
            or re.search(r"[a-z][A-Z]|[A-Za-z]\d", token)
            or (token.isupper() and len(token) >= 2)
        ):
            candidates.append(token)

    return list(dict.fromkeys(name.lower() for name in candidates))


def _contains_term(text: str, term: str) -> bool:
    def _contains_term(text: str, term: str) -> bool:
        """True if term appears as a whole word. Underscores count as separators,
    so 'user' matches 'get_user' but 'port' does not match 'report'."""
    pattern = rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])"
    return re.search(pattern, text) is not None

_RELEVANCE_IGNORE = {"what", "when", "does", "this", "that", "with", "from",
                     "into", "then", "explain", "trace", "happens", "main", "steps"}


def _relevance(source: str, question: str) -> int:
    """How many distinct question words appear as whole words in the source."""
    words = {
        w for w in re.findall(r"[a-z_]{4,}", question.lower())
        if w not in _RELEVANCE_IGNORE
    }
    text = source.lower()
    return sum(_contains_term(text, w) for w in words)

def search_project_code(root: str, query: str, max_results: int = 5):
    if not isinstance(query, str) or not query.strip():
        return "The query should not be empty."

    if not isinstance(max_results, int) or isinstance(max_results, bool) or max_results <= 0:
        return "max_results must be a positive integer."
    function_names = _extract_query_function_names(query)
    stop_words = {
        "where", "is", "the", "in", "how", "does", "a", "an",
        "to", "of", "for", "find", "search", "project", "explain",
        "relevant", "code", "file", "files", "modify", "anything",
        "please", "show", "tell", "don't", "do", "not", "and",
        "this", "that", "actual", "implementation", "initialized","implemented", "implement", "processing", "identify", "function",
"functions", "which", "what", "used", "uses", "work", "works",
"happens"
    }
    project_function_names = {
        name.lower() for name in get_project_function_names(root)
    }

    functions = [
        func
        for func in function_names
        if func in project_function_names
    ]
    

    terms = [
        word.strip(".,?!:;()[]{}\"'")
        for word in query.lower().split()
    ]
    terms = [word for word in terms if word and word not in stop_words]
    related_terms = {
    "database": ["supabase", "postgres", "postgresql", "db"],
    "connection": ["client", "connect", "create_client"],
    "initialized": ["initialize", "initialization", "setup"],
}

    for term in terms.copy():
        terms.extend(related_terms.get(term, []))

    terms = list(dict.fromkeys(terms))
    if not terms:
        return "Please provide more specific search terms."

    results = []

    for file in list_source_files(root):
        if (
    file.name in SKIP_FILES
    or "context.py" in file.parts
    or "tests" in file.parts
    
):
            continue

        try:
            matches=[]
            content = read_complete_file(root, str(file))
            parse=ast.parse(content)
            for node in ast.walk(parse):
                if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                    if node.name.lower() in functions:
                        matches.append(node)

        except (ValueError, OSError,SyntaxError):
            continue

        lines = content.splitlines()
        searchable = content.lower()
        filename = file.name.lower()

        matched_terms = [term for term in terms if term in searchable]

        if not matched_terms and not matches:
            continue

        score = len(matched_terms)
        if matches:
            score+=10

        # Give additional weight to filename matches
        score += 3 * sum(term in filename for term in terms)

        # Give additional weight to database-related imports
        if "from memora.database import" in searchable:
            score += 2

        matching_lines = []
        
        for line_number, line in enumerate(lines, start=1):
            matched = [term for term in terms if _contains_term(line.lower(), term)]
            number_of_matched_terms=len(matched)
            if matched:
                matching_lines.append({
                    "line": line_number,
                    "content": line.strip(),
                    "number_of_terms":number_of_matched_terms
                })
                
                
            else:
                continue
        matching_lines = sorted(
    matching_lines,
    key=lambda item: item["number_of_terms"],
    reverse=True
)[:5]    

        results.append({
            "file": str(file),
            "score": score,
            "matching_lines": matching_lines[:5],
            "matched_functions": [node.name for node in matches]
        })

    results.sort(key=lambda item: item["score"], reverse=True)

    return results[:max_results]

def extract_function_source(root:str,user_path:str,function_name=None,line_number=None):
    if function_name is None and line_number is None:
        raise ValueError("Provide either function_name or line_number.")
    if line_number is not None and (
    not isinstance(line_number, int)
    or isinstance(line_number, bool)
    or line_number < 1
):
        raise ValueError("line_number must be a positive integer.")
    file=read_complete_file(root,user_path)
    ast_parse=ast.parse(file)
    matches=[]
    
    for node in ast.walk(ast_parse):
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
            if function_name is not None:
                if node.name==function_name:
                    lines=file.splitlines()
                    start = min(
    [node.lineno] + [decorator.lineno for decorator in node.decorator_list]
)
                    extract={"start":start,"end":node.end_lineno,"actual_source_code":"\n".join(lines[start - 1:node.end_lineno])}
                    matches.append(extract)
            elif line_number is not None:
                if node.lineno<=line_number<=node.end_lineno:
                    lines=file.splitlines()
                    start = min(
    [node.lineno] + [decorator.lineno for decorator in node.decorator_list]
)
                    extract={"start":start,"end":node.end_lineno,"actual_source_code":"\n".join(lines[start - 1:node.end_lineno])}
                    matches.append(extract)
    if line_number is not None and matches:
        matches = [min(matches, key=lambda item: item["end"] - item["start"])]        


    if not matches:
        return []
    return matches
                

def get_project_function_names(root):
    function_names = set()

    for file in list_source_files(root):
        if (
            file.name in SKIP_FILES
            or "context.py" in file.parts
            or "tests" in file.parts): continue
        try:
            content = read_complete_file(root, str(file))
            tree = ast.parse(content)

            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    function_names.add(node.name)

        except (ValueError, OSError, SyntaxError):
            continue

    return function_names


def find_route_handlers(root: str, question: str) -> list[tuple[str, str]]:
    """Find FastAPI handler functions for API paths mentioned in the question,
    e.g. 'POST /index' -> ('src/memora/api.py', 'index')."""
    paths = set(re.findall(r"(?<![\w/])(/[a-z_][a-z0-9_/{}-]*)", question.lower()))
    if not paths:
        return []

    handlers = []
    for file in list_source_files(root):
        if file.name in SKIP_FILES or "tests" in file.parts:
            continue
        try:
            tree = ast.parse(read_complete_file(root, str(file)))
        except (ValueError, OSError, SyntaxError):
            continue

        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if (
                    isinstance(decorator, ast.Call)
                    and decorator.args
                    and isinstance(decorator.args[0], ast.Constant)
                    and isinstance(decorator.args[0].value, str)
                    and decorator.args[0].value.lower() in paths
                ):
                    handlers.append((str(file), node.name))
    return handlers


def _called_function_names(source: str, project_functions: set[str]) -> list[str]:
    """Project functions called in `source`, in the order they appear."""
    try:
        tree = ast.parse(textwrap.dedent(source))
    except SyntaxError:
        return []

    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            name = func.id                      # run_agent(...)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            name = func.value.id                # propose_edit.invoke(...)
        else:
            continue
        if name in project_functions:
            calls.append((node.lineno, name))

    return list(dict.fromkeys(name for _, name in sorted(calls)))


def _find_function_files(root: str, names: list[str]) -> list[tuple[str, str]]:
    """Find which file defines each function name, keeping the given order."""
    wanted = set(names)
    found = {}
    for file in list_source_files(root):
        if file.name in SKIP_FILES or "context.py" in file.parts or "tests" in file.parts:
            continue
        try:
            tree = ast.parse(read_complete_file(root, str(file)))
        except (ValueError, OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted:
                found.setdefault(node.name, (str(file), node.name))
    return [found[name] for name in names if name in found]

def build_code_context_with_sources(root: str, question: str) -> tuple[str, list[dict]]:
    results = search_project_code(root, question, max_results=8)

    relevant_files = list(dict.fromkeys(
        item["file"]
        for item in results
        if isinstance(item, dict) and "file" in item
    ))

    print("SEARCHED FILES:", relevant_files, flush=True)

    file_contents = []
    remaining_chars = int(os.getenv("MEMORA_CODE_CONTEXT_CHARS","8000"))
    max_files = 2
    injected_function_files = set()
    extracted_ranges = set()

    exact_matches = [
        (item["file"], function_name)
        for item in results
        if isinstance(item, dict)
        for function_name in item.get("matched_functions", [])
    ]
    exact_matches = find_route_handlers(root, question) + exact_matches
    step1_sources = []
    # 1. Extract functions matched by name.
    for file_path, function_name in exact_matches:
        extracted = extract_function_source(
            root,
            file_path,
            function_name=function_name
        )

        for function in extracted:
            key = (
                file_path,
                function["start"],
                function["end"]
            )

            if key in extracted_ranges:
                continue

            section = (
                f"\n--- FUNCTION: {file_path} | {function_name} ---\n"
                f"{function['actual_source_code']}\n"
            )

            if len(section) > remaining_chars:
                continue

            remaining_chars -= len(section)
            file_contents.append(section)
            step1_sources.append(function["actual_source_code"])
            extracted_ranges.add(key)
            injected_function_files.add(file_path)

    # 1b. Follow one level of calls (experimental, off by default: it made
    # answers worse, see eval/results/2026-12-23-call-following.json)
    if os.getenv("MEMORA_FOLLOW_CALLS") == "1":
        project_functions = get_project_function_names(root)
        already_named = {name for _, name in exact_matches}
        called = []
        for source in step1_sources:
            for name in _called_function_names(source, project_functions):
                if name not in already_named and name not in called:
                    called.append(name)

                candidates = []
        for file_path, function_name in _find_function_files(root, called):
            for function in extract_function_source(root, file_path, function_name=function_name):
                score = _relevance(function["actual_source_code"], question)
                if score > 0:
                    candidates.append((score, file_path, function_name, function))

        candidates.sort(key=lambda c: c[0], reverse=True)
        added = 0
        for score, file_path, function_name, function in candidates:
            if added >= 2:
                break
            key = (file_path, function["start"], function["end"])
            if key in extracted_ranges:
                continue
            section = (
                f"\n--- FUNCTION: {file_path} | {function_name} (called, relevance {score}) ---\n"
                f"{function['actual_source_code']}\n"
            )
            if len(section) > remaining_chars:
                print(f"SKIPPED (budget): {function_name} needs {len(section)}, "
                      f"{remaining_chars} left", flush=True)
                continue
            remaining_chars -= len(section)
            file_contents.append(section)
            extracted_ranges.add(key)
            injected_function_files.add(file_path)
            added += 1

    # 2. Extract enclosing functions using matching line numbers.
    for item in results:
        if not isinstance(item, dict) or "file" not in item:
            continue

        file_path = item["file"]

        for match in item.get("matching_lines", []):
            line_number = match["line"]

            extracted = extract_function_source(
                root,
                file_path,
                line_number=line_number
            )

            for function in extracted:
                key = (
                    file_path,
                    function["start"],
                    function["end"]
                )

                if key in extracted_ranges:
                    continue

                section = (
                    f"\n--- FUNCTION: {file_path} | "
                    f"lines {function['start']}-{function['end']} ---\n"
                    f"{function['actual_source_code']}\n"
                )

                if len(section) > remaining_chars:
                    continue

                remaining_chars -= len(section)
                file_contents.append(section)
                extracted_ranges.add(key)
                injected_function_files.add(file_path)

    # 3. File fallback.
    for file_path in relevant_files[:max_files]:
        if remaining_chars <= 0:
            break

        header = f"\n--- FILE: {file_path} ---\n"
        truncation_marker = "\n...[truncated]"

        available_chars = (
            remaining_chars
            - len(header)
            - 1
            - len(truncation_marker)
        )

        if available_chars <= 0:
            break

        content = read_file(
            root,
            file_path,
            max_chars=available_chars
        )

        if not isinstance(content, str):
            content = str(content)

        section = f"{header}{content}\n"

        if len(section) > remaining_chars:
            continue

        file_contents.append(section)
        remaining_chars -= len(section)

    # 4. Print diagnostics.
    print("\nINJECTED SOURCE BREAKDOWN:", flush=True)

    for section in file_contents:
        first_line = section.strip().splitlines()[0]

        print({
            "source": first_line,
            "characters": len(section),
            "type": (
                "function"
                if first_line.startswith("--- FUNCTION:")
                else "file"
            ),
        }, flush=True)

    print(
        "INJECTED CONTEXT CHARS:",
        sum(len(content) for content in file_contents),
        flush=True
    )

    # 5. Build search context.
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

    sources = [_section_to_source(section) for section in file_contents]
    return search_context, sources


def build_code_context(root: str, question: str) -> str:
    """Context only (kept for existing callers)."""
    return build_code_context_with_sources(root, question)[0]


def _section_to_source(section: str) -> dict:
    """Turn '--- FUNCTION: path | label ---\\n<code>' into a dict for the UI."""
    header, _, code = section.strip("\n").partition("\n")
    inner = header.strip("- ").strip()           # 'FUNCTION: path | label' or 'FILE: path'
    kind, _, rest = inner.partition(": ")
    file_path, _, label = rest.partition(" | ")
    return {
        "kind": kind.lower(),                     # 'function' or 'file'
        "file": file_path.strip().replace("\\", "/"),
        "label": label.strip() or None,           # function name or 'lines 12-30'
        "code": code.rstrip(),
    }
