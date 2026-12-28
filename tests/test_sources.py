from memora.codespace import build_code_context_with_sources


def test_returns_structured_sources(tmp_path):
    (tmp_path / "engine.py").write_text("def search_project_code():\n    return 1\n")
    context, sources = build_code_context_with_sources(
        str(tmp_path), "Explain search_project_code"
    )
    functions = [s for s in sources if s["kind"] == "function"]
    assert functions[0]["file"] == "engine.py"
    assert functions[0]["label"] == "search_project_code"
    assert "def search_project_code" in functions[0]["code"]
