from memora.codespace import search_project_code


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