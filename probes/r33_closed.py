"""Post-study routing control, with no answers or reference values supplied."""

import json
from collections import Counter

from dbe.confirmed_shadow import assess_strict
from dbe.context_demo import fixture
from dbe.context_types import Demo
from probes.horizon33 import CASES


def run():
    def never(*_args):
        calls.append(True)
        raise RuntimeError("raw requests must not reach host data callbacks")

    calls = []
    disposition = Counter()
    for scene, rows in CASES.items():
        for i, record in enumerate(rows):
            x = fixture(
                Demo(scene=scene, variant="base", brief=record[0], count=1),
                include_candidates=False,
            )
            r = assess_strict(
                x,
                tenant_id="testing",
                task_id="raw" + str(i),
                approval=never,
                confirmation=never,
                history=never,
                clock=never,
                provider=never,
            )
            if (
                r.preview_size
                or r.dispatch_allowed
                or r.reason != "explicit_confirmation_required"
            ):
                raise ValueError("unconfirmed preview")
            disposition[r.status] += 1
    if calls or dict(disposition) != {"clarify": 70}:
        raise ValueError("unexpected route")
    return dict(
        synthetic_only=True,
        paths=dict(disposition),
        opened_callbacks=len(calls),
        answer_count=0,
        dispatch_count=0,
        language_score=None,
    )


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
