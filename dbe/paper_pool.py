"""Independent review of externally proposed exam rubrics (internal preview only)."""

from typing import Any

from .context_types import Paper
from .question_alignment import render_context_question

Row = dict[str, Any]


def rank_pool(
    scene: Row,
    proposals: list[Paper],
    needs: Row,
    available: set[str],
    labels: dict[str, str],
) -> Row:
    """Veto wrong contracts before sorting. No external question text is echoed."""
    rows: list[Row] = []
    required = set(needs["required"])
    optional = set(needs["optional"])
    blocked = set(needs["forbidden"])
    for q in proposals:
        fields = set(q.fields)
        bonus = set(q.bonus)
        missing = required - fields
        prompt = render_context_question(dict(scene, fields=q.fields))
        reasons = []
        if q.question is not None and q.question != prompt:
            reasons.append("题干与受控字段不一致")
        if (fields | bonus) & blocked:
            reasons.append("含禁止项")
        if (fields | bonus) - available:
            reasons.append("缺少可用凭证")
        if missing:
            reasons.append("缺少必需项")
        if fields - required:
            reasons.append("多余硬条件")
        if bonus - optional:
            reasons.append("非本次偏好")
        # Optional objectives improve discrimination but cannot change eligibility
        # of packages passing the required checks. One point per test for burden.
        reward = 10 * len(fields & required) + 2 * len(bonus & optional)
        burden = len(fields) + len(bonus)
        rows.append(
            dict(
                id=q.id,
                fields=q.fields,
                bonus=q.bonus,
                question=prompt,
                eligible=not reasons,
                selected=False,
                missing=sorted(missing),
                score=reward - burden,
                reason="，".join(reasons) or f"覆盖得分 {reward}，考点成本 −{burden}",
            )
        )
    rows.sort(
        key=lambda r: (
            not r["eligible"],
            -r["score"],
            sorted(r["fields"]),
            sorted(r["bonus"]),
            r["id"],
        )
    )
    ok = rows[0]["eligible"]
    rows[0]["selected"] = ok
    chosen = rows[0]["fields"] if ok else []
    assessed = rows[0]["bonus"] if ok else []
    return {
        **needs,
        "papers": rows,
        "selected": chosen,
        "optional": assessed,
        "policy": "submitted-papers/1",
        "status": "ready" if ok else "abstain",
        "weights": {
            k: 10 if k in required else 2 if k in assessed else 0 for k in labels
        },
    }
