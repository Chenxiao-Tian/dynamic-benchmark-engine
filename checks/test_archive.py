from pathlib import Path

import pytest

from dbe.archive import LocalArchive, audit
from dbe.experiments import study_arm
from dbe.scenarios import dinner


def test_regrade_archive_and_reject_tamper(tmp_path: Path, monkeypatch):
    path = tmp_path / "attempts.gz"
    writer = LocalArchive(path)
    study_arm(dinner(), "fixed", sink=writer)
    manifest = writer.seal()
    monkeypatch.setattr(
        "dbe.runtime.invoke", lambda *a, **kw: pytest.fail("new dispatch")
    )
    assert audit(path, manifest)["attempts"] == manifest["runs"] * 6
    with path.open("ab") as item:
        item.write(b"x")
    with pytest.raises(ValueError, match="digest mismatch"):
        audit(path, manifest)
