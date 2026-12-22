from memora.codespace import build_code_context, find_route_handlers


def make_project(tmp_path):
    (tmp_path / "api.py").write_text(
        'from fastapi import FastAPI\n'
        'app = FastAPI()\n\n'
        '@app.post("/index")\n'
        'def index(body):\n'
        '    return {"status": "started"}\n'
    )
    return tmp_path


def test_finds_handler_for_mentioned_route(tmp_path):
    root = make_project(tmp_path)
    assert find_route_handlers(str(root), "What happens when POST /index is called?") == [("api.py", "index")]


def test_ignores_file_paths(tmp_path):
    root = make_project(tmp_path)
    assert find_route_handlers(str(root), "Explain src/index in this repo") == []


def test_route_handler_is_injected_into_context(tmp_path):
    root = make_project(tmp_path)
    context = build_code_context(str(root), "Trace what happens when POST /index is called.")
    assert "def index(body)" in context