from probes.r33_closed import run


def test_raw_language_never_authorizes_supplier():
    result = run()
    assert result["opened_callbacks"] == 0 and result["answer_count"] == 0
    assert result["paths"] == {"clarify": 70}
    assert result["language_score"] is None
