"""One filing: what it is doing, and everything a caller may read.

A filing runs in bursts rather than straight through. It goes until it needs
the claimant for something, a texted code or a check of the answers or the
signature, and then it stops and waits. Stopping costs nothing while it waits.
The answer arriving over HTTP is what starts it again, from the line it
stopped on.

That is why there is no waiting machinery in this file. The graph itself is the
thing that is paused, so there is no background task holding a question and
nothing to poll.

The browser is the one thing a pause cannot preserve, and never will be. A
saved filing brings back every answer the claimant gave and never their login,
so whoever is filing signs in again.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from enum import StrEnum
from pathlib import Path
from typing import Any

import logs
import metrics
from agent.kit.browser.capture import redacted_screenshot
from agent.kit.browser.session import Session, Sessions
from agent.kit.journey.base import Agent
from agent.kit.journey.steps import Steps
from services.filing.events import Event, EventLog, Kind
from services.live.view import LiveView
from services.live.watch import SignatureWatch

log = logs.get(__name__)

# The stops only the claimant can answer. The screen greys out its answer box
# for these, and `answer()` refuses them, both from this one line, because
# when they were decided separately the screen called the signature terminal
# and the API happily accepted a value for it anyway.
TERMINAL_ASKS = ("signature",)


class Status(StrEnum):
    """Where a filing is. `needs_human` is a resting state, not a failure."""

    pending = "pending"
    running = "running"
    needs_human = "needs_human"
    done = "done"
    failed = "failed"


class FilingRun:
    """One filing, and its LangGraph thread."""

    def __init__(
        self,
        *,
        target: dict,
        secrets: Any,
        sessions: Sessions,
        agent_class: type[Agent],
        checkpointer: Any,
        artifacts: Path,
        watch_for_signature: bool = False,
        poll_seconds: float = 5.0,
    ) -> None:
        self.id = uuid.uuid4().hex
        self.target = target
        self.status = Status.pending
        self.stopped_at: str | None = None
        self.error: str | None = None
        self.screenshot: Path | None = None
        self.confirmation: str | None = None
        self.submitted_at: float | None = None
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.readback: dict[str, str] = {}
        self.steps: list[dict] = []
        self.asked: dict | None = None            # what it is waiting for

        self.log = EventLog()
        self.view = LiveView(is_open=self._needs_to_see_the_page,
                             label=f"run {self.id[:8]}")

        self._secrets = secrets
        self._sessions = sessions
        self._agent_class = agent_class
        self._checkpointer = checkpointer
        self._artifacts = artifacts
        self._watch = watch_for_signature
        # How often the signature watch looks. Short in tests so one does not
        # wait minutes for the watch to give up.
        self._poll_seconds = poll_seconds

        self._parked_at: float | None = None
        self._counted = False
        self._watching: asyncio.Task | None = None
        self._expiry: asyncio.Task | None = None
        self._session: Session | None = None
        self._agent: Agent | None = None
        self._task: asyncio.Task | None = None

    def __repr__(self) -> str:
        return f"<FilingRun {self.id[:8]} {self.status}>"

    # ------------------------------------------------------------- narration

    def emit(self, kind: Kind, message: str, data: dict | None = None) -> Event:
        return self.log.emit(kind, message, data)

    def _narrate(self, kind: str, message: str, data: dict | None = None) -> None:
        """What an agent calls. It never imports this module's enum."""
        self.emit(Kind(kind), message, data)
        if kind == "step":
            self.steps.append({"heading": message, "url": (data or {}).get("url")})
        if kind == "readback":
            self.readback = dict(data or {})
        if kind == "step":
            metrics.PAGES.labels(kind=(data or {}).get("kind", "page")).inc()

    # -------------------------------------------------------------- lifecycle

    def launch(self) -> asyncio.Task:
        """Start the filing in the background and return at once."""
        if self._task is None:
            self._task = asyncio.create_task(self._advance(start=True))
        return self._task

    async def _give_up_eventually(self) -> None:
        """Let the browser go once the portal's own session would have lapsed.

        Not a failure of ours: the portal signs people out, and holding a dead
        session open helps nobody. The filing ends rather than sitting there
        looking answerable, because resuming it would land on a login page.
        """
        await asyncio.sleep(float(self.target.get("session_lasts_seconds", 600)))
        if self.finished:
            return
        self.stopped_at = "session expired"
        self.status = Status.failed
        self.error = ("nobody answered in time, and the portal's sign-in "
                      "lasts only so long")
        log.info("gave up waiting for an answer",
                 extra={"waiting_on": (self.asked or {}).get("ask"),
                        "waited_seconds": self.target.get(
                            "session_lasts_seconds")})
        self.emit(Kind.error, "We waited as long as the portal allows",
                  {"waited_seconds": self.target.get("session_lasts_seconds")})
        await self._finish()

    async def _stop_waiting(self) -> None:
        """Cancel the give-up timer, whatever happens first."""
        expiry, self._expiry = self._expiry, None
        if expiry is None or expiry.done():
            return
        expiry.cancel()
        try:
            await expiry
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("the give-up timer failed on its way down")

    async def _stop_watching(self) -> None:
        """Put the signature watch down before anything else moves.

        It polls the page on a timer. Left running it keeps reading a page that
        is about to be closed, and then calls `_finish` a second time, so the
        run emits two `done` events and its browser is closed underneath a task
        still using it.
        """
        watching, self._watching = self._watching, None
        if watching is None or watching.done():
            return
        watching.cancel()
        try:
            await watching
        except asyncio.CancelledError:
            pass                          # what cancelling it is supposed to do
        except Exception:
            # Everything the signature watch does happens in that task: reading
            # the confirmation, setting the status, finishing the run. An
            # exception in it used to be discarded here, so a filing could end
            # with neither a `submitted` nor an `expired` event and no reason.
            log.exception("the signature watch failed on its way down")

    async def answer(self, value: str) -> None:
        """Give the filing what it asked for, and let it carry on.

        Raises:
            RuntimeError: if it is not waiting for anything.
            ValueError: if the answer is not one of the options offered.
        """
        if self.finished:
            raise RuntimeError(
                f"run {self.id[:8]} has finished, so there is nothing to answer")
        if self.asked is None:
            raise RuntimeError(f"run {self.id[:8]} is not waiting for an answer")
        if self.asked.get("ask") in TERMINAL_ASKS:
            # The signature is the one stop nobody but the claimant can answer.
            # Accepting a value here resumed the graph, closed the browser and
            # left the claim unsignable, with the authenticated session gone
            # so it could not be reopened.
            raise ValueError(
                f"{self.asked['ask']!r} is not something anybody can answer "
                "for them. Only they can")
        offered = self.asked.get("options") or ()
        if offered and value not in offered:
            raise ValueError(
                f"{value!r} is not one of the answers offered: {list(offered)}")
        if self._parked_at is not None:
            metrics.PARKED_SECONDS.labels(
                ask=self.asked.get("ask", "unknown")).observe(
                    time.time() - self._parked_at)
            self._parked_at = None
        self.asked = None
        await self._stop_waiting()
        self._task = asyncio.create_task(self._advance(resume=value))

    def _needs_to_see_the_page(self) -> bool:
        """Is the person being asked about something on the page in front of us?

        The signature, and any box we could not fill. Both are questions about
        what is on screen, and an are-you-human word is printed on the page,
        and asking somebody to answer that without showing it to them is not a
        question, it is a guessing game. The filing is parked either way, so
        the page is idle while they look.
        """
        return ((self.asked or {}).get("ask") in ("field", "signature")
                and not self.finished)

    @property
    def waiting(self) -> bool:
        return self.asked is not None

    @property
    def finished(self) -> bool:
        return self.finished_at is not None

    # ------------------------------------------------------------ the driving

    async def _advance(self, *, start: bool = False, resume: Any = None) -> None:
        """Run the graph until it needs a person again, or finishes."""
        from langgraph.types import Command

        # Marks every line logged from here on as this filing's, including
        # from the graph, the browser and the watch. `_advance` is always its
        # own task, so this reaches nothing else.
        logs.bind(self.id[:8], self._secrets.redact)
        self.status = Status.running
        if start:
            self.started_at = time.time()
            log.info("filing started",
                     extra={"agency": self.target.get("id"),
                            "portal": self.target.get("website")})
            self.emit(Kind.start, f"Filing with {self.target['agency']}",
                      {"goal": self.target.get("what", "")})
        try:
            if start:
                await self._open()
            graph = self._graph()
            incoming: Any = ({"pages": 0} if start
                             else Command(resume=resume))
            result = await graph.ainvoke(incoming, config=self._config())
        except Exception as exc:
            # Redacted here too. The event copy below always was, but this one
            # is handed to callers by `snapshot()` and drawn on their screen,
            # and a Stagehand error can quote the page it failed on.
            self.error = self._secrets.redact(f"{type(exc).__name__}: {exc}")
            self.status = Status.failed
            # The stack, once, where an operator can reach it. The claimant
            # gets the sentence below and should not get a traceback; whoever
            # has to fix it gets everything, and until this line existed there
            # was no way for them to see a filing had failed at all.
            log.exception(
                "filing stopped",
                extra={"agency": self.target.get("id"),
                       "page": self.steps[-1].get("heading") if self.steps
                       else None,
                       "pages_done": len(self.steps),
                       "waiting_on": (self.asked or {}).get("ask")})
            self.emit(Kind.error, "We stopped rather than guess at an answer",
                      {"detail": self._secrets.redact(str(exc))})
            await self._finish()
            return

        stops = result.get("__interrupt__") or ()
        if stops:
            self.asked = dict(stops[0].value)
            self._parked_at = time.time()
            self.status = Status.needs_human
            # The same shape the REST read gives, not the raw ask. The screen
            # branches on `kind` and `terminal`, and sending it `ask` meant a
            # review showed no answers and the signature showed a code box
            # instead of the live page.
            log.info("waiting for the claimant",
                     extra={"waiting_on": self.asked.get("ask"),
                            "field": self.asked.get("field"),
                            "options": len(self.asked.get("options") or ())})
            self.emit(Kind.gate, self.asked.get("prompt", "We need you"),
                      self._asked_dict() or {})
            if self.asked.get("ask") == "signature":
                self.stopped_at = "signature"
                if self._watch:
                    # Alongside, not awaited. Waiting here means nobody can
                    # see the filing resting at the signature until the watch
                    # has already given up, so the live page was never on
                    # offer during the only window it matters in.
                    self._watching = asyncio.create_task(
                        self._await_signature())
            if self._watching is None:
                # Every other stop gets a deadline too. Only the signature had
                # one, and the code gate is the *first* stop every filing
                # reaches, so a filing nobody answered held its Chromium and
                # its authenticated portal session for the life of the
                # process, one per abandoned claim.
                self._expiry = asyncio.create_task(self._give_up_eventually())
            return

        self.stopped_at = result.get("stopped_at") or self.stopped_at
        self.status = self._resting_status()
        log.info("filing came to rest",
                 extra={"status": str(self.status),
                        "stopped_at": self.stopped_at,
                        "pages_done": len(self.steps),
                        "agency": self.target.get("id")})
        await self._finish()

    def _resting_status(self) -> Status:
        """What a filing that stopped without submitting should report.

        `done` used to be the fallback for everything that was not the
        signature or a correction, which put "no way forward", the agent
        saying it could not get any further, in the same bucket as success.
        The screen then showed a green "your claim is filled in and waiting for
        you" card for a filing that had stalled on page one with nothing filled.

        So the mapping is stated outcome by outcome now, and anything
        unrecognised is a failure rather than a success. A benefits claim is
        the wrong place to guess in the optimistic direction.
        """
        if self.stopped_at in ("signature", "correction"):
            return Status.needs_human          # a person can still act
        if self.stopped_at == "submitted":
            return Status.done
        if not self.error:
            self.error = (f"the filing stopped at {self.stopped_at!r} "
                          "without submitting anything")
        return Status.failed

    async def _await_signature(self) -> None:
        """Hold the session open while they sign, and record what came back."""
        assert self._session is not None
        ttl = float(self.target.get("session_lasts_seconds", 600))
        watch = SignatureWatch(
            ttl_seconds=ttl, poll_seconds=self._poll_seconds,
            viewer_present=lambda: self.view.viewer_present,
            on_note=self._watch_note,
        )
        self.emit(Kind.watching, "Waiting for you to sign", {"seconds": int(ttl)})
        outcome = await watch.wait(self._session.page, self.view.lock)
        if outcome is None:
            # `stopped_at` stays "signature": that is where the filing got to,
            # and it is worth recording. What was wrong was the status:
            # nothing set one, so a run whose browser is closed and whose
            # portal session has lapsed kept reporting `needs_human`, the
            # resting state that means a person can still act through us. They
            # cannot; the claim is on the portal for them to sign themselves.
            self.status = Status.failed
            self.error = ("nobody signed before the portal's sign-in lapsed, "
                          "so we stopped holding it open")
            log.info("gave up waiting for the signature",
                     extra={"agency": self.target.get("id"),
                            "waited_seconds": int(ttl)})
            self.emit(Kind.expired, "We stopped watching for your signature",
                      {"note": "Nothing is lost. The claim is still there."})
            # Finish even though nobody signed. Otherwise the browser stays
            # open for the life of the process, one leaked Chromium per
            # filing nobody came back to, and the live view keeps offering a
            # page that is no longer being watched.
            await self._finish()
            return

        self.confirmation = outcome["confirmation"]
        self.submitted_at = time.time()
        self.stopped_at = "submitted"
        self.asked = None
        # Filed is finished. It rested at `needs_human` waiting for a
        # signature, and once that signature has been given and the agency has
        # acknowledged it, saying anything else is a lie to them.
        self.status = Status.done
        log.info("claim filed",
                 extra={"agency": self.target.get("id"),
                        # The number the agency gave, which is theirs and not
                        # private, and the one thing worth having afterwards.
                        "confirmation": self.confirmation})
        self.emit(Kind.submitted, "Your claim is filed", outcome)
        await self._finish()

    def _watch_note(self, message: str, data: dict) -> None:
        """The watcher's only way to say something, redacted on the way out: a
        failed reload can carry a URL with a session token in it."""
        self.emit(Kind.note, message,
                  {"detail": self._secrets.redact(str(data.get("detail", "")))})

    def _count_it(self) -> None:
        """Record how this filing ended, once.

        It used to be counted when it stopped at the signature, because a
        filing resting there never finished and counting only finished ones
        showed nothing after a day of them. The cost was that the count was
        latched at `needs_human` before the outcome was known, so a claim that
        was then actually filed was never counted as `done`, and after the
        status mapping was fixed, `done` counted only dead ends. A dashboard
        read failures as successes.

        Every stop now has the portal's deadline on it, so a filing always
        reaches an end: filed, given up on, or failed. Counting there means
        the label says what actually happened.
        """
        if self._counted:
            return
        self._counted = True
        agency = str(self.target.get("id") or "unknown")
        metrics.FILINGS.labels(status=str(self.status), agency=agency).inc()
        if self.started_at is not None:
            metrics.FILING_SECONDS.labels(agency=agency).observe(
                time.time() - self.started_at)

    async def _open(self) -> None:
        session = self._session = await self._sessions.open(
            self.target, self._secrets)
        self.view.attach(session.page)
        self._agent = self._agent_class(steps=Steps(
            session=session,
            secrets=lambda: self._secrets,
            narrate=self._narrate,
        ))

    def _graph(self) -> Any:
        assert self._agent is not None
        return self._agent.compiled(self._checkpointer)

    def _config(self) -> dict:
        # The run id is the thread id, so a restart finds the same filing.
        return {"configurable": {"thread_id": self.id},
                "recursion_limit": 60}

    async def _finish(self) -> None:
        await self._stop_watching()
        await self._stop_waiting()
        try:
            if self._session is not None:
                await self._capture(self._session.page)
                self.view.detach()
        finally:
            # The browser goes back whatever happened above. A screenshot that
            # raises must not be the reason a Chromium outlives the filing.
            if self._session is not None:
                await self._sessions.close(self._session)
                self._session = None
        # Nothing is waiting on a finished filing. Leaving the ask in place
        # meant the read still described a gate, the screen still drew an
        # answer box, and answering it resumed the graph against a browser
        # that had already been handed back.
        self.asked = None
        self._parked_at = None
        self.finished_at = time.time()
        self._count_it()
        self.emit(Kind.done, "Finished",
                  {"status": str(self.status), "stopped_at": self.stopped_at})
        self.log.close()

    async def _capture(self, page: Any) -> None:
        """A final screenshot, with every private value blacked out first."""
        self.screenshot = None
        try:
            self._artifacts.mkdir(parents=True, exist_ok=True)
        except Exception:
            # Silent until now, and indistinguishable from a run that had no
            # page to photograph. A full disk or an unwritable directory is
            # worth one line.
            log.warning("no screenshot: cannot write to %s", self._artifacts,
                        exc_info=True)
            return
        shot = self._artifacts / f"run_{self.id[:8]}.png"
        covered = await redacted_screenshot(
            page, shot, self._secrets.sensitive_renderings())
        if covered is None:
            # Deliberately noisy: a filing that produced no artifact is worth
            # knowing about, and silence would look like success.
            log.warning("no screenshot kept: the page could not be redacted")
            self.emit(Kind.note, "No screenshot kept",
                      {"why": "the page could not be redacted safely"})
            return
        self.screenshot = shot
        if covered:
            self.emit(Kind.note, "Final screen saved",
                      {"redacted_regions": covered})

    # ------------------------------------------------------------ what to read

    def snapshot(self) -> dict:
        """What a caller is allowed to read. No values from the record."""
        return {
            "id": self.id,
            "status": str(self.status),
            "portal": self.target.get("agency"),
            "target": self.target.get("id"),
            "pages_filled": len(self.steps),
            "steps": [{"heading": s.get("heading", "")} for s in self.steps],
            "gate": self._asked_dict(),
            "readback": self.readback,
            "confirmation": self.confirmation,
            "submitted_at": self.submitted_at,
            "stopped_at": self.stopped_at,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "events": len(self.log),
        }

    def _asked_dict(self) -> dict | None:
        if self.asked is None:
            return None
        out = {"kind": self.asked.get("ask"),
               "prompt": self.asked.get("prompt", ""),
               "options": list(self.asked.get("options") or ()),
               "field": self.asked.get("field")}
        # Stated, not left for the screen to work out again. The rule for
        # which stops come with the live page lives in one method, and the
        # screen was re-deriving it as "the terminal ones", so at a box we
        # could not fill the server opened the page and the screen drew no
        # page at all, under copy reading "it's on the page below".
        out["shows_page"] = self._needs_to_see_the_page()
        if out["kind"] in TERMINAL_ASKS:
            out["terminal"] = True
            out["heading"] = self.steps[-1]["heading"] if self.steps else None
        return out
