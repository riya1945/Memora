# Memora

**A local-first AI coding assistant with persistent project memory and approval-gated edits.**

Memora runs on a laptop with a small local model (Ollama). It keeps knowledge about your projects outside the model, retrieves the relevant source code before answering, and never lets the model write to your files directly. Code changes are proposals that you review and approve.

Status: working prototype. Evaluation numbers and known limitations are below.

## Why it exists

Small local models are private and free to run, but they fail in ways that are easy to miss: they give fluent answers with no supporting evidence, they print tool calls as plain text, and some spend most of their output budget on hidden reasoning. Memora is an attempt to recover reliability through system design instead of a bigger model: deterministic code retrieval, a strict tool boundary, and an approval step for every edit.

## What it does

- **Code mode:** ask about a selected project. Memora searches the project, extracts the relevant functions with Python's `ast`, and answers from that source.
- **Edit proposals:** ask for a change and Memora produces a diff. Nothing is written until you approve it in the UI.
- **Actions:** run the project's tests, inspect Git changes, or open a file in VS Code through tools.
- **Everyday mode:** persistent memory (Supabase Postgres with pgvector and row-level security), categorised by a local classifier and retrieved under a token budget.
- **Automation hooks:** `POST /index` refreshes a project's memory. n8n workflows (webhook to Memora, scheduled digest) were built and tested locally; the exported workflow files are not in this repository yet.

## Safety design

- The model supplies only a relative file path. The project root comes from server-side configuration and is never taken from the model.
- Paths are resolved and sandboxed to the project. `.env`, `.git` and `.venv` are blocked.
- Edits are proposals. `old_text` must match the file exactly once, and the server builds the new file. Syntax validation of Python edits before approval is planned.
- The original file's hash is stored with each proposal and checked again at approval. If the file changed in the meantime, the approval is refused.
- A proposal can only move out of `pending` once, so a repeated click or replayed request cannot apply it twice.
- Approve and reject are API endpoints, not agent tools. The model cannot call them.
- Proposals and memories are stored per owner with row-level security.

These rules are covered by tests in `tests/test_security.py`: stale-file refusal, successful approval with no temporary file left behind, parent-directory escape, absolute paths outside the project, blocked `.env` and `.git`, and a prompt-injection file that cannot unlock `.env`.

What this does and does not show: the tool layer enforces the boundary in code, so a successful prompt injection still cannot read `.env` or write a file. It does not stop a model from being misled or from giving a wrong explanation.

## Architecture

```
Browser UI (static/index.html)
   |
FastAPI (api.py)
   |-- Code mode, explanation  -> build_code_context() -> model (no tools)
   |-- Code mode, action       -> LangGraph agent with tools
   |-- Code mode, edit         -> generate_edit() -> propose_edit -> pending proposal
   |-- /proposals/{id}/approve -> hash check -> atomic write
   |-- Everyday mode           -> memory retrieval -> LangGraph agent
   |
Supabase (Postgres + pgvector + RLS)    Ollama (local model)
```

Key modules:

| File | Role |
|---|---|
| `src/memora/api.py` | FastAPI endpoints and request routing |
| `src/memora/codespace.py` | Source discovery, AST extraction, code search, safe paths, file reading, edit application |
| `src/memora/agent/agent.py` | LangGraph graphs, model configuration, edit generation |
| `src/memora/tools/tools.py` | Tools exposed to the agent |
| `src/memora/memory/` | Store, retrieval (FAISS), policy, service |
| `src/memora/context/` | Token budgeting and context selection |

### Why explanations use no tools

With tools attached, the chat template of the small model I tested pushes it to answer in function-call JSON instead of prose. I confirmed this by running identical messages with and without tools bound: only the bound version failed. So explanations are answered from deterministically retrieved source with no tools, and tools are used only for actions. If retrieval finds nothing, the model is not called and the answer is a fixed "not found".

## Evaluation (baseline)

Nine tasks, two attempts each, on `qwen3:4b` on a 6 GB RTX 3050. Tasks cover explaining a function, tracing a flow, cross-file questions, an unanswerable question, and two edits.

| Metric | Result |
|---|---|
| Full-task passes | 4 / 18 |
| Expected facts found | 28 / 68 |
| Grounding passes | 4 / 18 |
| Median latency | 146 seconds |

Failure causes for the 12 failed attempts on tasks 2 to 7: 6 retrieval misses and 6 misreads. The unanswerable question and the rename edit passed. The multiplication edit failed both times because the model merged two expressions onto one line.

This baseline predates the changes described under "Since the baseline". It is a small sample, and I have not yet re-run the full suite on the current setup.

### Since the baseline (not yet re-measured on the full suite)

- Explanations now use the tool-free path described above.
- With `llama3.2:3b`, a code explanation takes about 3 seconds for the model call, against 35 to 80 seconds on `qwen3:4b`, which spent its output budget on hidden reasoning even with reasoning switched off.
- Running the tests through the tool took about 1 second for the model call.
- A question about code that does not exist returns "not found" without calling the model.
- Explanation quality from the 3B model is still shallow and sometimes wrong. In one run it described `build_graph` as validating edits by blending it with a neighbouring function. My check only verifies that function names mentioned in an answer exist, so it did not catch this.

## Model findings (6 GB GPU)

| Model | Observation |
|---|---|
| `qwen3:4b` | Calls tools, but spends hundreds to thousands of tokens on hidden reasoning, giving 40 to 140 seconds per task |
| `qwen2.5-coder:3b` | Fast (about 1 second) but printed tool calls as plain text, so no tool ran |
| `llama3.2:3b` | Calls tools correctly and is fast, but answers in function-call JSON when tools are attached to an explanation request |

The model is a setting (`MEMORA_LLM_MODEL`), so people with more VRAM can use a larger one and should expect better results.

## Setup

Requirements: Python 3.13, Ollama, a Supabase project, Git.

```bash
git clone <this repository>
cd Memora
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -r requirements.txt
pip install -e .
ollama pull llama3.2:3b
```

Create a `.env` file (never commit it):

```
SUPABASE_URL=...
SUPABASE_KEY=...
USER_EMAIL=...        # the Supabase user Memora signs in as
USER_PASS=...
MEMORA_LLM_MODEL=llama3.2:3b
MEMORA_NUM_CTX=8192
MEMORA_REASONING=     # leave empty for models without a thinking mode
VSCODE_EXECUTABLE=... # optional, for the open-in-VS-Code tool
```

Run:

```bash
uvicorn memora.api:app --reload --reload-dir src
```

Open http://localhost:8000, then index a project once with `POST /index` (body: `{"root": "<path>", "name": "<project name>"}`).

Not yet included: the Supabase table definitions and policies. Until they are added as a SQL file, setup requires recreating the `memories`, `projects` and `edit_proposals` tables by hand.

Tests:

```bash
pytest
```

## Limitations

- Small local models are slow or shallow at multi-file reasoning. Expect wrong or incomplete explanations on trace questions.
- Retrieval is keyword and AST based. It does not follow call chains, and a question that needs several linked functions can miss one.
- The name check does not verify that an explanation is correct.
- Approval is all-or-nothing. There is no audit log beyond proposal records, and no per-field or per-share permissions.
- Prompt-injection resistance is at the tool layer only.
- Memory uses a hosted Supabase project, so it needs an internet connection.
- Some tests write to the real database; they should be mocked.
- The UI is a plain page and needs a redesign.

## Roadmap

1. Re-run the full evaluation on the current setup and publish the comparison against the baseline.
2. Syntax validation of Python edits before they are shown for approval.
3. A proposal history endpoint as an audit trail.
4. Action buttons (run tests, Git changes) so actions do not rely on matching phrases in a message.
5. Export the n8n workflows and add a Docker Compose file for the API and n8n, with Ollama staying on the host.
6. GitHub Actions running the tests, and the database schema as a SQL file.
7. UI redesign with a proper diff viewer.
