"""Build a deterministic, disconnected, read-only reviewer demonstration.

The only inputs are the five built-in synthetic recipes and their six variants.
Never package arbitrary task files, application state, credentials or user data.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
from typing import Any

from dbe.context import evaluate
from dbe.context_demo import catalog, fixture
from dbe.context_types import Demo

WEB = Path(__file__).resolve().parents[1] / "web"
SCENES = ("breakfast", "ride", "fitness", "shopping", "meeting")
VARIANTS = ("base", "update", "switch", "revoke", "expired", "noise")
OUTPUT = (
    "at",
    "trigger",
    "previous_required",
    "labels",
    "facts",
    "required",
    "optional",
    "forbidden",
    "reasons",
    "papers",
    "packages",
    "delivery",
    "status",
    "message",
    "decision_id",
    "reference",
    "brief",
)
MARKER = "<!doctype html>\n<!-- Totem synthetic Context replay v1 -->"


def records() -> dict[str, Any]:
    """Recompute both handoff outcomes. Never simulate a grant change in JS."""
    titles = []
    samples = {}
    for s in catalog()["scenes"]:
        if s["id"] not in SCENES:
            continue
        variants = []
        for v in s["variants"]:
            if v["id"] not in VARIANTS:
                continue
            variants.append([v["id"], v["title"]])
            for late in (False, True):
                demo = Demo(scene=s["id"], variant=v["id"], revoke_before_delivery=late)
                result = evaluate(fixture(demo))
                if (late or result["status"] != "ready") and result["delivery"]:
                    raise ValueError("unexpected delivery")
                key = f"{demo.scene}/{demo.variant}/{int(late)}"
                samples[key] = {k: result[k] for k in OUTPUT}
        titles.append(dict(id=s["id"], title=s["title"], variants=variants))
    if len(samples) != len(SCENES) * len(VARIANTS) * 2:
        raise ValueError("incomplete synthetic catalog")
    return dict(scenes=titles, samples=samples)


def inert_json(obj: Any) -> str:
    # Data is enclosed by a non-executing JSON script tag. HTML raw-text parsing
    # must never see an end tag, even for a future fixture containing markup.
    data = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return "".join(f"\\u{ord(c):04x}" if c in "<>&\u2028\u2029" else c for c in data)


def _hash(contents: str) -> str:
    digest = hashlib.sha256(contents.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def _read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def _shared() -> str:
    # Keep only the renderer and escaping helpers. No online request handlers,
    # service bootstrap or user authentication in the standalone artifact.
    ui = _read("ui.js")
    view = _read("context.js")
    source = "\n".join(
        [
            ui[: ui.index("export function chrome(")],
            view[view.index("const states =") : view.index("export function context(")],
            view[view.index("export function changeContext(") :],
        ]
    ).replace("export ", "")
    if any(
        unsafe in source for unsafe in ("fetch(", "XMLHttpRequest", "import ", "eval(")
    ):
        raise ValueError("review bundled renderer")
    return source


_STYLE = """
:root { --rail:0px }
body { background:var(--bg) }
main { max-width:1190px }
header { background:var(--nav); color:white; border:0; font-weight:600 }
header .group { flex-wrap:nowrap }
header svg { width:28px; height:28px }
header small { color:#c0cde4; font-size:12px }
#samples { display:grid; align-content:space-between; gap:15px }
#samples .pair { gap:12px; grid-template-columns:repeat(2,minmax(0,1fr)) }
#brief { color:#263959; font-size:15px; line-height:1.8; margin-top:4px }
#samples small { font-size:12px }
#samples .row { gap:10px }
#samples .link { min-height:30px }
#samples .switch { min-height:32px }
#samples .row .link { color:#344fc3 }
#samples .switch input { width:17px; height:17px }
#ctx-review { scroll-margin:15px }
@media (max-width:540px) {
 header small { display:none }
 header { font-size:13px }
}
"""

_BOOT = """
const bundle = JSON.parse($('records').textContent)
const state = { scene: 'fitness', variant: 'update', late: false }
const ctx = {}
function drawReplay(focusId) {
  const scene = bundle.scenes.find((it) => it.id === state.scene)
  const result = bundle.samples[[state.scene, state.variant, Number(state.late)].join('/')]
  ctx.result = result
  ctx.section = result.papers.length ? 'papers' : 'facts'
  ctx.compare = null
  $('screen').innerHTML = head('Context 选卷回放',
      '内置 5 个场景、6 种变体和 2 种交付复核条件。固定样本仅供内部比较，不能修改需求或发送内容。') +
    '<div class="ctx-layout"><section class="panel pad" id="samples">' +
      '<div class="pair">' +
      select('任务场景', 'ctx-scene', bundle.scenes.map((it) => [it.id,it.title]), state.scene) +
      select('场景变体', 'ctx-variant', scene.variants, state.variant) +
      '</div><div><small>本次合成需求</small><p id="brief">' + esc(result.brief) +
      '</p></div><div class="row">' +
      check('模拟交付前撤权', 'ctx-revoke', state.late) +
      btn('restore', '回到初始示例', 'reset', 'link') +
      '</div></section><section class="panel pad" id="ctx-preview" aria-live="polite">' +
      preview(ctx) + '</section></div>' + review(ctx)
  if (focusId) $(focusId)?.focus({ preventScroll: true })
}
document.addEventListener('change', ({target}) => {
  if (target.id === 'ctx-compare') return changeContext(ctx, 'ctx-compare', target.value)
  if (target.id === 'ctx-scene') state.scene = target.value
  else if (target.id === 'ctx-variant') state.variant = target.value
  else if (target.id === 'ctx-revoke') state.late = target.checked
  else return
  drawReplay(target.id)
})
document.addEventListener('click', ({target}) => {
  const command = target.closest('[data-act]')
  if (!command) return
  if (command.dataset.act === 'restore') {
    Object.assign(state, { scene:'fitness', variant:'update', late:false })
    drawReplay('ctx-scene')
  } else if (command.dataset.act === 'ctx-section') {
    changeContext(ctx, 'ctx-section', command.dataset.id)
  }
})
drawReplay()
"""


def render() -> str:
    data = inert_json(records())
    style = _read("studio.css") + "\n" + _read("context.css") + _STYLE
    script = "(() => {\n'use strict'\n" + _shared() + _BOOT + "\n})()"
    if "</script" in script.lower() or "</style" in style.lower():
        raise ValueError("unexpected raw text terminator")
    csp = (
        "default-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'; "
        f"script-src {_hash(script)} {_hash(data)}; style-src {_hash(style)}"
    )
    return f"""{MARKER}
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Totem ｜ Context 选卷 · 离线合成回放</title>
<style>{style}</style>
</head>
<body>
<header><div class="group">{_read("mark.svg")}Totem <small>Benchmark &amp; Eval</small></div>
<span>只读 · 离线合成回放</span></header>
<main id="screen">
<h1>Context 选卷回放</h1>
<p>若当前预览器不支持交互，请先保存文件，再用浏览器打开。此文件无需联网。</p>
</main>
<script type="application/json" id="records">{data}</script>
<script>{script}</script>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    target = parser.parse_args().out
    if target.suffix.lower() != ".html":
        parser.error("choose an .html output path")
    if target.exists():
        with target.open("rb") as stream:
            if stream.read(len(MARKER)) != MARKER.encode():
                parser.error("refusing to overwrite an unrelated file")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render(), encoding="utf-8", newline="\n")
    print(f"{target} | 60 synthetic cases | {target.stat().st_size} bytes")


if __name__ == "__main__":
    main()
