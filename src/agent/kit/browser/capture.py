"""Takes a picture of the page, with the citizen's private details blacked out.

A filing keeps a picture of its last screen so there is something to look at
afterwards when a claim goes wrong. That picture must not be a copy of
somebody's Social Security number sitting in a folder, so the private values
are covered over before the shot is taken and uncovered again after.

It finds those values by looking for the values themselves, not by guessing at
positions. And if it cannot cover them, it saves nothing. An uncovered
screenshot is worse than no screenshot.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from agent.kit.browser.patience import patiently

# The marker is checked for afterwards: an overlay left behind would silently
# corrupt every later screenshot of the same page.
LAYER_ID = "__civara_redaction__"

# Where do these values appear, and where on screen is that? Runs in the page,
# because the page is the only thing that knows how it laid itself out.
_FIND = r"""
(values) => {
  const rects = [];
  const push = (b) => {
    if (b && b.width > 0 && b.height > 0) {
      // A couple of pixels of bleed, so antialiased glyph edges do not survive.
      rects.push([b.x - 2, b.y - 2, b.width + 4, b.height + 4]);
    }
  };

  // 1. the fields we typed into
  for (const el of document.querySelectorAll('input,textarea,select')) {
    const v = (el.value || '').trim();
    if (v && values.some(s => v.includes(s))) push(el.getBoundingClientRect());
  }

  // 2. text the portal prints back at them: the review page, and the case that
  //    leaked, because markup like <li>ssn: ...</li> is not an element
  //    `perceive()` can see.
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const node = walk.currentNode;
    const text = node.nodeValue || '';
    for (const s of values) {
      // Only the matched run of characters, not the whole node. A review row is
      // one text node reading "ssn: 123-45-6789", and covering all of it would
      // hide the label too, and a debug artifact you cannot read the labels of
      // is barely an artifact.
      let from = 0;
      for (;;) {
        const at = text.indexOf(s, from);
        if (at < 0) break;
        const range = document.createRange();
        range.setStart(node, at);
        range.setEnd(node, at + s.length);
        for (const b of range.getClientRects()) push(b);
        from = at + s.length;
      }
    }
  }
  return rects;
}
"""

_COVER = r"""
(rects) => {
  const layer = document.createElement('div');
  layer.id = '__civara_redaction__';
  for (const r of rects) {
    const box = document.createElement('div');
    box.style.cssText =
      'position:fixed;background:#000;z-index:2147483647;pointer-events:none;'
      + `left:${r[0]}px;top:${r[1]}px;width:${r[2]}px;height:${r[3]}px`;
    layer.appendChild(box);
  }
  document.body.appendChild(layer);
  return layer.childElementCount;
}
"""

_UNCOVER = f"""
() => {{
  const layer = document.getElementById('{LAYER_ID}');
  if (layer) layer.remove();
  return document.getElementById('{LAYER_ID}') === null;
}}
"""


def _called(body: str, *arguments: object) -> str:
    """A function and its arguments, as one expression.

    Stagehand's `evaluate` takes an expression and no arguments; Playwright's
    takes a function and any number. Calling the function ourselves, with the
    arguments baked in as JSON, is the one form both understand, and the
    values baked in here are the citizen's own, so they must not be logged.
    """
    packed = ", ".join(json.dumps(argument) for argument in arguments)
    return f"({body.strip()})({packed})"


async def redacted_screenshot(
    page: Any,
    path: str | Path,
    values: Iterable[str],
    *,
    min_length: int = 4,
) -> int | None:
    """Write a screenshot with every sensitive value blacked out."""
    wanted = sorted({v for v in values if v and len(v) >= min_length},
                    key=len, reverse=True)
    try:
        rects = await patiently(
            lambda: page.evaluate(_called(_FIND, wanted))) if wanted else []
        covered = await patiently(
            lambda: page.evaluate(_called(_COVER, rects)))
        try:
            await page.screenshot(path=str(path))
        finally:
            removed = await page.evaluate(_called(_UNCOVER))
        if not removed:
            # We cannot prove the page is clean again, so we cannot trust what
            # we just wrote either.
            Path(path).unlink(missing_ok=True)
            return None
        return int(covered)
    except Exception:
        # Fail closed. No screenshot is a small cost; an unredacted one is not.
        with contextlib.suppress(Exception):
            await page.evaluate(_called(_UNCOVER))   # the page may be gone
        Path(path).unlink(missing_ok=True)
        return None
