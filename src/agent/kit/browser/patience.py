"""Reading a page that may be moving under us.

A click usually takes the browser somewhere new, and arriving somewhere new
throws away the workspace the old page was using. A read that lands in that
gap comes back as `-32000 Cannot find context with specified id`. Nothing is
broken; the read simply arrived a moment too early.

Waiting first does not help, because the wait can return inside the same gap.
Reading again is the only thing that works, so that is all this does.

It is deliberately narrow. That one error is retried and every other failure is
raised at once, because a broad `except` here once turned a plain API mistake
into "a person cannot see this element" and had the veto refuse every action on
every page.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

# The message Chrome sends when the context a read was addressed to is gone.
LOST_THE_PAGE = "cannot find context"


def navigated_away(exc: BaseException) -> bool:
    return LOST_THE_PAGE in str(exc).lower()


async def patiently(read: Callable[[], Awaitable[Any]], *,
                    tries: int = 4, pause: float = 0.25) -> Any:
    """Do a page read again if the page moved on before it landed."""
    for attempt in range(tries):
        try:
            return await read()
        except Exception as exc:
            if not navigated_away(exc) or attempt == tries - 1:
                raise
            await asyncio.sleep(pause * (attempt + 1))
