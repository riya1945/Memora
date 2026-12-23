from memora.codespace import search_project_code

from memora.codespace import build_code_context


def test_follows_call_from_route_handler_into_other_file(tmp_path, monkeypatch):
    (tmp_path / "api.py").write_text(
        'from fastapi import FastAPI\n'
        'from agent import run_agent\n'
        'app = FastAPI()\n\n'
        '@app.post("/agent")\n'
        'def agent(body):\n'
        '    return run_agent(body)\n'
    )
    (tmp_path / "agent.py").write_text(
        'def run_agent(text):\n'
        '    return "graph result"\n'
    )
    question = "Trace the /agent endpoint."

    monkeypatch.delenv("MEMORA_FOLLOW_CALLS", raising=False)
    assert "(called)" not in build_code_context(str(tmp_path), question)

    monkeypatch.setenv("MEMORA_FOLLOW_CALLS", "1")
    context = build_code_context(str(tmp_path), question)
    assert "def agent(body)" in context
    assert "run_agent (called" in context
    assert "def run_agent(text)" in context


def test_unrelated_question_finds_nothing(tmp_path):
    (tmp_path / "store.py").write_text(
        "def save():\n    raise NotImplementedError('local mode')\n"
    )
    result = search_project_code(
        str(tmp_path),
        "Where is Stripe payment processing implemented in this project? "
        "Identify the relevant file and function.",
    )
    assert not result or isinstance(result, str)


def test_real_word_still_matches(tmp_path):
    (tmp_path / "billing.py").write_text("def charge_stripe():\n    pass\n")
    result = search_project_code(str(tmp_path), "Where is Stripe used?")
    assert result and not isinstance(result, str)

def test_picks_the_relevant_callee_not_the_first(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORA_FOLLOW_CALLS", "1")
    (tmp_path / "api.py").write_text(
        'from fastapi import FastAPI\n'
        'from helpers import check_edit, run_graph\n'
        'app = FastAPI()\n\n'
        '@app.post("/agent")\n'
        'def agent(body):\n'
        '    check_edit(body)\n'
        '    return run_graph(body)\n'
    )
    (tmp_path / "helpers.py").write_text(
        'def check_edit(body):\n'
        '    return "edit"\n\n'
        'def run_graph(body):\n'
        '    project_context = "langgraph execution"\n'
        '    return project_context\n'
    )
    context = build_code_context(
        str(tmp_path),
        "Trace the /agent endpoint to langgraph execution and how project context is passed.",
    )
    assert "run_graph (called" in context
    assert "check_edit (called" not in context