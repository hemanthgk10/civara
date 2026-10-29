"""Gets a browser, and gives it back.

Filing a claim means driving a real browser through a real government website,
so every filing gets its own. One each, because a browser remembers who signed
in: share one and a claimant ends up looking at somebody else's claim. This is
the only file that starts a browser, so it is the only place that has to
remember to close one.

A browser is expensive to hold open, and a parked filing holds one for as long
as the portal keeps the claimant signed in.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

import logs
from agent.kit.record.secrets import VaultLike

log = logs.get(__name__)

# Deliberately narrow. When the claimant signs, they are shown a picture of
# this window at its real size, inside a card on their screen. A wide browser
# would make the wording they are agreeing to too small to read.
VIEWPORT = {"width": 720, "height": 1000}

# The deployed mock portal sleeps when nobody is using it and takes about 50
# seconds to wake up. That is the portal being slow, not us being broken, so
# the first visit is given room to wait. Only the first: once the site is
# awake the ordinary timeouts are right, and a filing that hangs later should
# fail rather than sit there. Passed per call because Stagehand, unlike
# Playwright, has nowhere to set a default.
COLD_START_SECONDS = 90


@dataclass
class Session:
    """One browser, the page in it, and what it is filing."""

    id: str
    page: Any
    stagehand: Any
    target: dict
    _browser: Any = None


def _mirror(note: Any) -> None:
    """Say what Stagehand said, in our shape and with our run id on it."""
    level = str(getattr(note, "level", "info")).lower()
    log.log(logging.ERROR if "error" in level else logging.WARNING,
            "stagehand: %s", getattr(note, "message", note),
            extra={"source": "stagehand"})


class Sessions:
    """Hands out browsers and takes them back.

    Also keeps a list of the ones currently out, so `shutdown` can close
    whatever is still open when the process stops.
    """

    def __init__(self, *, headless: bool = True) -> None:
        self.headless = headless
        self._open: dict[str, Session] = {}

    def model_for(self, record: VaultLike | None):
        """Where Stagehand should send its questions for a model.

        A method rather than a plain import so the tests can override it and
        answer those questions themselves. That is what lets them use the real
        browser and the real Stagehand without a network or an API key.
        """
        from agent.kit.llm import stagehand_model

        return stagehand_model(record)

    async def open(self, target: dict,
                   record: VaultLike | None = None) -> Session:
        """Start a browser for one filing.

        Pass the citizen's record. Stagehand writes its own prompts out of
        whatever is on the page, and a review page prints the claimant's
        Social Security number straight back, so the record has to be handed
        down to Stagehand rather than kept alongside it. Without it nothing
        gets blanked out.
        """
        from stagehand.browser import LocalBrowser
        from stagehand.stagehand import Stagehand

        browser = await LocalBrowser().launch(headless=self.headless)
        stagehand = None
        try:
            stagehand = await Stagehand.create(
                browser=browser,
                model=self.model_for(record),   # masks the citizen's own values
                cache=True,
                self_heal=False,
                # Stagehand narrates every observation to stderr at INFO, in
                # its own format, uncorrelated with anything. Quietened to
                # errors, and those are mirrored into our own lines by
                # `on_log` so they carry the run id like everything else.
                #
                # Its errors still reach stderr as well: the notification
                # handler writes there before calling `on_log`, so the level is
                # the only lever and there is no setting that captures without
                # also printing.
                logging={"level": "error", "format": "pretty",
                         "on_log": _mirror},
            )
            page = await stagehand.browser.context.active_page()
            if page is None:
                raise RuntimeError("Stagehand gave us a browser with no page")
            await page.set_viewport_size(VIEWPORT["width"], VIEWPORT["height"])
        except BaseException:
            # Close it here or it is lost. The browser is not on the list yet,
            # so nothing else can find it to close, not even `shutdown`.
            log.exception("could not start a browser for this filing")
            for thing in (stagehand, browser):
                if thing is not None:
                    try:
                        await thing.close()
                    except Exception:
                        # This is the leak the comment above describes: the
                        # browser is not on the list, so nothing else can ever
                        # find it. If closing fails here it is orphaned, and
                        # this line is the only trace it will ever leave.
                        log.exception("orphaned a browser we could not close")
            raise

        session = Session(id=uuid.uuid4().hex, page=page, stagehand=stagehand,
                          target=target, _browser=browser)
        self._open[session.id] = session
        log.info("browser open", extra={"session": session.id[:8],
                                        "open_now": len(self._open)})
        return session

    async def close(self, session: Session) -> None:
        self._open.pop(session.id, None)
        for thing in (session.stagehand, session._browser):
            if thing is not None:
                try:
                    await thing.close()
                except Exception:
                    # A browser that will not close cleanly is not worth
                    # failing a filing over. The claim matters and the browser
                    # is scaffolding. But a Chromium that outlives its filing
                    # costs 300MB and used to leave no trace at all, so the
                    # failure is worth a line even though it is not worth
                    # raising.
                    log.warning("a browser would not close",
                                extra={"session": session.id[:8]},
                                exc_info=True)

    async def shutdown(self) -> None:
        for session in list(self._open.values()):
            await self.close(session)

    @property
    def count(self) -> int:
        return len(self._open)
