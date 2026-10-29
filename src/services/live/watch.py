"""Waits for the person to sign, and records what the agency says back.

It holds the browser open no longer than the portal keeps them signed in, and
gives up quietly rather than leaving a browser running for hours.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from typing import Any

import logs
from agent.kit.browser.patience import patiently

log = logs.get(__name__)

CONFIRMATION = re.compile(
    r"(?:confirmation|receipt|reference)\s*(?:number|no\.?|code|#)?\s*[:#]?\s*"
    r"([A-Z0-9][A-Z0-9-]{5,})", re.I)
SUBMITTED = re.compile(
    r"claim (?:was )?submitted|successfully (?:filed|submitted)|"
    r"submission (?:is )?complete", re.I)


async def read_outcome(page: Any) -> dict | None:
    """Has it been filed? Returns the confirmation, or None to keep waiting."""
    text = await patiently(
        lambda: page.evaluate("(() => document.body.innerText)()"))
    match = CONFIRMATION.search(text)
    if match:
        line = next((ln.strip() for ln in text.splitlines()
                     if match.group(1) in ln), "")
        return {"confirmation": match.group(1), "detail": line[:200]}
    if SUBMITTED.search(text):
        # Filed, but this agency does not hand out a number. Say so plainly
        # rather than inventing one.
        line = next((ln.strip() for ln in text.splitlines()
                     if SUBMITTED.search(ln)), "")
        return {"confirmation": None, "detail": line[:200]}
    return None


class SignatureWatch:
    """Holds a session open until they sign, or until the portal's TTL runs
    out.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float,
        poll_seconds: float,
        viewer_present: Callable[[], bool],
        on_note: Callable[[str, dict], None],
    ) -> None:
        self._ttl = ttl_seconds
        self._poll = poll_seconds
        self._viewer_present = viewer_present
        self._on_note = on_note

    @property
    def ttl_seconds(self) -> float:
        return self._ttl

    async def wait(self, page: Any, lock: asyncio.Lock) -> dict | None:
        """Watch until it is filed, or the deadline passes."""
        deadline = time.monotonic() + self._ttl

        while time.monotonic() < deadline:
            await asyncio.sleep(self._poll)
            try:
                async with lock:
                    if not self._viewer_present():
                        await page.reload(wait_until="domcontentloaded")
                    outcome = await read_outcome(page)
            except Exception as exc:
                # A reload can fail because the session expired underneath us.
                # That is the deadline arriving early, not a filing failure.
                #
                # It returns None afterwards, which the caller cannot tell from
                # an ordinary timeout, so a reload that crashed on the first
                # poll and a claimant who simply never came back are reported
                # identically. This line is the difference.
                log.warning("lost sight of the claim page", exc_info=True)
                self._on_note("Lost sight of the claim page", {"detail": str(exc)})
                return None
            if outcome is not None:
                return outcome

        return None
