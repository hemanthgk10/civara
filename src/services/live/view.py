"""Shows the real agency page to the person, and relays their clicks back to it.

A link could not do this. The signed-in session lives in a browser on the
server and no cookie can cross to theirs, so the page is brought to them
instead of sending them to it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from agent.kit.browser.patience import patiently

VIEWER_GRACE_SECONDS = 15.0


class LiveView:
    """A window onto the page a filing is holding open for a signature."""

    def __init__(self, *, is_open: Callable[[], bool], label: str = "run") -> None:
        self._is_open = is_open
        self._label = label
        self._page: Any = None
        self._lock = asyncio.Lock()
        self._viewing_until: float = 0.0

    @property
    def lock(self) -> asyncio.Lock:
        """Shared with the signature watcher."""
        return self._lock

    @property
    def page(self) -> Any:
        """The page being shown, or None."""
        return self._page

    def attach(self, page: Any) -> None:
        self._page = page

    def detach(self) -> None:
        """Nothing to view once the browser context is closed."""
        self._page = None

    def available(self) -> bool:
        """May they see and operate the live page right now?"""
        return self._page is not None and self._is_open()

    @property
    def viewer_present(self) -> bool:
        """Has a frame been fetched recently enough to assume they are watching?"""
        return time.monotonic() < self._viewing_until

    async def screen(self) -> bytes:
        """A JPEG of the live page.

        Raises:
            RuntimeError: if the filing is not parked at a signature, or its
                browser has already been released. Callers should treat this as
                a conflict: there is nothing to show, and that is not an error.
        """
        page = self._require()
        self._viewing_until = time.monotonic() + VIEWER_GRACE_SECONDS
        async with self._lock:
            # Named keys, not a list: one browser hands an array back as a
            # list and the other as something you index by string, and the
            # first live signature failed on `size[0]` with a bare KeyError.
            # `document.body.scrollHeight` under-reports: on the mock's
            # certification page it says 258 while the submit button's bottom
            # is at 290, so the frame was cropped *above* the tick box, the
            # signature field and the button. Somebody was being asked to sign
            # on a picture that did not contain the thing to sign. The
            # document element is the honest one; take the larger of the two.
            size = await patiently(lambda: page.evaluate(
                "(() => ({w: window.innerWidth, h: Math.max(120, Math.min("
                "  Math.max(document.body.scrollHeight,"
                "           document.documentElement.scrollHeight),"
                "  window.innerHeight))}))()"))
            return await page.screenshot(
                type="jpeg", quality=60,
                clip={"x": 0, "y": 0,
                      "width": int(size["w"]), "height": int(size["h"])})

    async def act(self, action: str, **kw: Any) -> None:
        """Relay one of their inputs to the live page.

        Raises:
            RuntimeError: if the filing is not parked at a signature.
            ValueError: if `action` is not one this relays.
            KeyError: if the action's required coordinates or text are missing.
        """
        page = self._require()
        self._viewing_until = time.monotonic() + VIEWER_GRACE_SECONDS
        async with self._lock:
            if action == "click":
                await _click(page, float(kw["x"]), float(kw["y"]))
            elif action == "type":
                await _type(page, str(kw["text"]))
            elif action == "key":
                await _press(page, str(kw["key"]))
            elif action == "scroll":
                await _scroll(page, float(kw.get("dy", 0)))
            else:
                raise ValueError(f"unknown action {action!r}")

    def _require(self) -> Any:
        if not self.available():
            raise RuntimeError(f"{self._label} has no live page to operate")
        return self._page


# Relaying somebody's gesture, whichever browser is underneath.
#
# Stagehand's page has no `mouse` and no `keyboard`; it takes coordinates and
# text directly. Playwright's has both and nothing else. Every relayed click
# and keystroke went to `page.mouse` and raised, and the screen swallowed the
# error, so the certification page arrived as a picture nobody could tick a
# box on, which is the one moment in a filing that has to work.


async def _click(page: Any, x: float, y: float) -> None:
    if hasattr(page, "mouse"):
        await page.mouse.click(x, y)
    else:
        await page.click(x, y)


async def _type(page: Any, text: str) -> None:
    if hasattr(page, "keyboard"):
        await page.keyboard.type(text)
    else:
        await page.type(text)


async def _press(page: Any, key: str) -> None:
    if hasattr(page, "keyboard"):
        await page.keyboard.press(key)
    else:
        await page.key_press(key)


async def _scroll(page: Any, dy: float) -> None:
    if hasattr(page, "mouse"):
        await page.mouse.wheel(0, dy)
    else:
        # Stagehand scrolls from a point rather than from wherever the mouse
        # happens to be, so it is told the middle of the window.
        await page.scroll(360, 500, 0, dy)
