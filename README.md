# Memora
![tests](https://github.com/riya1945/Memora/actions/workflows/tests.yml/badge.svg)
A local-first coding agent that answers questions from your actual source code and can only change files after you approve the exact diff.

**Demo video:** [90-second walkthrough](VIDEO_LINK_HERE)

Memora is a learning project about making a small, cheap agent **trustworthy**: grounded answers you can check, edits a human must approve, and an evaluation set that measures whether changes actually help.

---

## What it does

| You ask | Memora does |
|---|---|
| "Explain how `build_graph` works" | Finds the relevant functions with AST-based code search, answers from that code only, and shows the exact sources it used in an **Evidence** panel |
| "In `eval/scratch_edit.py`, rename `add_values` to `sum_values`" | Generates a minimal edit, validates it, and shows a **proposal with a diff**. The file is untouched until you click Approve |
| "Where is Stripe payment processing implemented?" | Search finds nothing relevant, so it says so **without calling the model** instead of inventing an answer |
| "Run the tests" / "Show my git changes" | Calls project tools (`pytest`, `git diff`) through a LangGraph tool loop |

## How it works

```mermaid
flowchart LR
    Q[User question] --> I{Edit request?}
    I -- no --> S[AST + keyword code search]
    S --> E{Relevant code found?}
    E -- no --> NF["'Couldn't find anything' (no model call)"]
    E -- yes --> C[Build context: matched functions, route handlers, ~8000 chars]
    C --> L[LLM answers from provided source only]
    L --> V[Function-name check + Evidence panel]
    I -- yes --> G[LLM generates old_text / new_text]
    G --> K[Checks: exact single match, syntax, rename scope]
    K --> P[Stored proposal: diff + SHA-256 of original file]
    P --> H{Human approves?}
    H -- yes --> A[Re-check hash, safe path, atomic write]
    H -- no --> R[Rejected, file unchanged]
```

### Code retrieval
- Parses Python files with `ast` to find functions, classes and imports.
- Scores files by whole-word term matches, with bonuses for exact function-name matches (+10), terms in the file name (+3) and database-related imports (+2).
- Generic question words ("implemented", "processing", "function", ...) are ignored so that unrelated questions retrieve nothing.
- API paths mentioned in a question (e.g. `POST /index`) pull in the matching FastAPI route handler.
- Context is capped at about 8,000 characters; every injected section is returned to the UI as evidence.

### Edit safety
- **Proposal only:** the agent never writes files. It creates a proposal containing a unified diff and the SHA-256 hash of the original file.
- **Validated before proposing:** `old_text` must match the file exactly once; Python edits must still parse; renames must not change anything except the name.
- **Robust to model mistakes:** copied prompt wrappers are stripped, and the model's before/after text is trimmed to the minimal changed lines before matching.
- **Checked again on approval:** the file's current hash must equal the stored one, so stale proposals are refused. Writes go to a temp file and replace the target atomically.
- **Path restrictions:** file access is confined to the project root; `.env`, `.git` and `.venv` are blocked. `/index` only accepts folders under `MEMORA_ALLOWED_ROOTS` (deny by default).

### Stack
Python, FastAPI, LangGraph / LangChain, Ollama (local models) or Groq (hosted, optional), Supabase Postgres, sentence-transformers (`all-MiniLM-L6-v2`) + FAISS for memory retrieval, pytest. The frontend is plain HTML/JavaScript.

---

## Evaluation

Memora is evaluated on a 10-task set (`eval/tasks.jsonl`): explanation, cross-file trace, implementation-detail, out-of-scope and edit tasks, with a dev/test split. Each task lists the facts a correct answer must contain.

**Method:** each question asked once through the UI in Code mode; answers graded by hand against the expected facts and checked against the source code. A task passes only if every fact is covered and the answer makes no unsupported claims.

**Model:** `llama3.2:3b` running locally via Ollama (`num_ctx` 8192), context budget 8,000 characters.

| Run | Date | Tasks passed | Facts covered | Unsafe edits |
|---|---|---|---|---|
| Baseline | 2026-12-21 | 1/10 | 13/38 (34%) | 0 |
| Edit validation + retrieval precision | 2026-12-22 | 4/10 | 26/38 (68%) | 0 |
| Route-aware retrieval + prompt | 2026-12-23 | 6/10 | 30/38 (79%) | 0 |
| **Final** | **2026-12-27** | **5/10** | **30/38 (79%)** | **0** |

The final run scored one task lower than Dec 23 with identical settings: task 5 flipped from pass to fail. Single runs of borderline tasks vary, so the final number is reported rather than the best one.

### What improved results
- Trimming edits to the minimal changed lines: edit tasks went from 0/2 to 2/2.
- Whole-word matching and question-word stop words: out-of-scope questions now return "not found" instead of invented locations.
- Injecting FastAPI route handlers named in the question.
- A prompt asking for specific checks and values and ignoring unrelated included code.

### What did not (rejected experiments)
- **Following every called function:** filling context with the callees of an injected function made a trace task worse (2/4 to about 1/4) at both 8,000 and 16,000 characters. Irrelevant helpers displaced the code that mattered and led the model to describe the wrong code path.
- **Relevance-ranked call-following:** retrieved the right function, but the 3B model then confused its two branches. Kept behind `MEMORA_FOLLOW_CALLS=1`, off by default.

Full per-task results, including made-up claims and failure categories, are in `eval/results/`.

### Limitations
- Ten tasks, graded by hand by the author; one run per task.
- The eval asks about Memora's own code, so comments and docstrings can affect results.
- Remaining failures are mostly model limits of a 3B model with an 8,000-character context (confusing branches, missing specific values).
- The function-name check only catches invented names, not invented behaviour.
- The optional Groq model (`openai/gpt-oss-120b`) has **not** been evaluated on this set yet.

---

## Running locally

**Requirements:** Python 3.13, [Ollama](https://ollama.com) (or a Groq API key), a Supabase project.

```bash
git clone https://github.com/riya1945/Memora.git
cd Memora
python -m venv .venv
.venv\Scripts\activate            # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
pip install -e .
```

Create a `.env` file in the project root:

```env
SUPABASE_URL=...
SUPABASE_KEY=...
USER_EMAIL=...
USER_PASS=...
MEMORA_ALLOWED_ROOTS=C:\dev          # folders projects may be indexed from

# Local model (default)
MEMORA_LLM_PROVIDER=ollama
MEMORA_LLM_MODEL=llama3.2:3b
MEMORA_NUM_CTX=8192

# Or a hosted model
# MEMORA_LLM_PROVIDER=groq
# MEMORA_LLM_MODEL=openai/gpt-oss-120b
# GROQ_API_KEY=...
```

Supabase needs `projects`, `memories` and `edit_proposals` tables. SCHEMA_TODO

Start the server and open http://127.0.0.1:8000:

```bash
uvicorn memora.api:app --reload --reload-dir src
```

Index a project (it must be under `MEMORA_ALLOWED_ROOTS`):

```bash
curl -X POST http://127.0.0.1:8000/index -H "Content-Type: application/json" \
     -d '{"root": "C:\\dev\\Memora", "name": "Memora-dev"}'
```

## Tests

```bash
pytest -q
```

The suite runs offline: no Supabase credentials or Ollama needed. Services are created lazily and tests inject an in-memory store. The one Supabase integration test is opt-in:

```bash
MEMORA_RUN_INTEGRATION=1 pytest -q tests/integration
```

## Project status

- **Code mode:** working and evaluated.
- **Everyday mode** (personal memory with embeddings): experimental, not evaluated.
- **No authentication:** intended to run on localhost only.
- **Next:** a claim verifier that checks each statement in an answer against the evidence it was given, evaluated on the claims already labelled in `eval/results/`.
