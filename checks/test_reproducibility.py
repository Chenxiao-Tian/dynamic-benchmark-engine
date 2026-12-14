import json
from pathlib import Path

import pytest

from dbe.wire import digest


def test_only_timing_and_environment_may_differ(tmp_path):
    from probes.reproducibility import compare, projection

    original = Path("evidence/study")
    for name in ("comparison.json", "streams.json", "witnesses.json"):
        (tmp_path / name).write_bytes((original / name).read_bytes())
    streams = json.loads((tmp_path / "streams.json").read_text())
    summary = json.loads((tmp_path / "comparison.json").read_text())

    def save():
        (tmp_path / "streams.json").write_text(json.dumps(streams))
        summary["hash_records"] = digest(streams)
        (tmp_path / "comparison.json").write_text(json.dumps(summary))

    streams[0]["candidate_results"]["rule"]["elapsed_ms"] += 1
    summary["python"] = "other-patch"
    save()
    assert compare(projection(original), projection(tmp_path))["streams"] == 40
    # Aggregate accuracy can stay unchanged while evidence changes.
    streams[0]["candidate_results"]["rule"]["verdict_hash"] = "changed"
    save()
    with pytest.raises(ValueError, match="dinner"):
        compare(projection(original), projection(tmp_path))
    (tmp_path / "witnesses.json").write_text("{}")
    with pytest.raises(ValueError, match="witness"):
        projection(tmp_path)
