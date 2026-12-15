"""Use a fresh pip --target install, never import from the checkout."""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
from fastapi.testclient import TestClient  # noqa: E402

from dbe import local_pilot  # noqa: E402
from probes.context_eval_next import predict  # noqa: E402

assert Path(local_pilot.__file__).resolve().is_relative_to(root)
assert Path(predict.__file__).resolve().is_relative_to(root)
with (
    TemporaryDirectory() as d,
    TestClient(local_pilot.create_app(str(Path(d) / "store.db"))) as c,
):
    assert c.get("/").status_code == 200
    for name in sorted(local_pilot.ASSETS):
        assert c.get("/assets/" + name).status_code == 200
    for role in ("reviewer", "operator", "approver", "consumer"):
        assert (
            c.post("/session", data={"tenant": "demo", "role": role}).status_code == 200
        )
        if role == "reviewer":
            assert (
                c.post("/api/r3/review", json={"variant": "update", "count": 1}).json()[
                    "preview"
                ]["minutes"]
                == "20"
            )
    assert (
        "未执行"
        in c.post(
            "/api/r3/consume",
            json={"scene": "fitness", "variant": "update", "token": "example"},
        ).json()["message"]
    )
print(
    "R3.1 installed wheel: assets, migrations, role views, preview and disabled dispatch verified"
)
