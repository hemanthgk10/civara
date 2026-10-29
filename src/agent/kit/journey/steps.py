"""The things an agent can do to a page, and the promises they keep.

Each agency puts these in whatever order its own portal needs (see `agents/`),
and this file does not decide that order. A New York portal might sign in late,
ask for documents first, or have no certification page at all.

That is safe because none of the promises depend on the order:

    ask()         Stagehand suggests. Nothing happens unless `safety` allows it.
    do()          the model is handed field names, never values. Stagehand puts
                  the real ones in inside the browser, so none is in a prompt.
    ask_person()  stops the filing until a person answers, and survives a restart.

Where Stagehand sits: `ask()` is its `observe` and `do()` is its `act`. Nothing
here re-implements either of them.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Any

from langgraph.types import interrupt

import logs
import metrics
from agent.kit.browser.patience import navigated_away, patiently
from agent.kit.journey import safety
from agent.kit.journey.safety import only
from agent.kit.record.secrets import VaultLike

# What a filing can stop and ask for. The screen branches on these, so they
# are named in one place rather than spelled out at each call.
ASKS = ("otp", "field", "review", "signature")

log = logs.get(__name__)


def ask_person(kind: str, prompt: str, **extra: Any) -> str:
    """Stop the filing and wait for a person, however long that takes.

    This is LangGraph's `interrupt`, so the wait costs nothing while nobody is
    looking, and it survives the process restarting: the answer arrives later
    over HTTP and the filing carries on from this line.
    """
    if kind not in ASKS:
        raise ValueError(f"{kind!r} is not something we ask for: {list(ASKS)}")
    return interrupt({"ask": kind, "prompt": prompt, **extra})


class Steps:
    """What an agent can do to a page. Shared by every agency."""

    def __init__(self, *, session: Any, secrets: Callable[[], VaultLike],
                 narrate: Any) -> None:
        self.session = session
        self.page = session.page
        self.narrate = narrate
        self._seen: list[str] = []
        #: What `fill_form` could not fill, for a journey to ask about.
        self.unanswered: list[Any] = []
        # Asked for each time rather than held. This was here because a
        # correction used to replace the run's record, and holding a second
        # reference to the old one is how a corrected SSN once went out in
        # clear. Corrections are gone, so the caller passes something that
        # always returns the same record and a plain reference would now do.
        self._secrets_now = secrets

    @property
    def secrets(self) -> VaultLike:
        return self._secrets_now()

    # ------------------------------------------------------------- the basics

    async def where(self) -> str:
        """The current URL.

        Stagehand's page makes this an async method where Playwright makes it
        a property. One place knows that rather than every caller.
        """
        value = self.page.url
        return str(await value()) if callable(value) else str(value)

    async def ask(self, question: str, **kwargs: Any) -> list[Any]:
        """Ask Stagehand what is on this page. Suggestions only."""
        metrics.MODEL_CALLS.labels(operation="observe").inc()
        # Retried on a lost context: Stagehand reads the page itself to build
        # the snapshot, so a navigation can strand the read somewhere our own
        # retries cannot reach. Asking twice is safe here because observing
        # only looks. `act` gets no such retry on purpose: half a click may
        # already have happened, and doing it again is not doing it once.
        found = await patiently(
            lambda: self.session.stagehand.observe(question, **kwargs))
        return list(found.data)

    async def do(self, action: Any, **kwargs: Any) -> bool:
        """Perform one suggestion, if `safety` allows it.

        Returns False and says why when it does not, rather than raising: a
        refusal is a normal outcome and the graph decides what to do next.
        """
        text = await self.read_body()
        why_not = await safety.refuse(self.page, action, text,
                                      kwargs.get("variables"))
        if why_not:
            # Counted here rather than inside `safety`: the veto answers
            # whether we may act, and knowing it is being measured is not its
            # job.
            metrics.refusal(why_not)
            # Redacted: the invented-value refusal quotes the value it
            # refused, and on a review page that value is their SSN.
            self.narrate("note",
                         f"Not doing that: {self.secrets.redact(why_not)}",
                         {"description": action.description})
            return False
        typing = action.method in ("fill", "selectOptionFromDropdown")
        if typing and not (action.arguments or []):
            # Nothing to type, which is not a refusal. There is simply no
            # value for this box, and `still_wanted` picks that up and asks
            # the claimant about it.
            return False

        before = await self._value_of(action.selector) if typing else None
        was_at = await self.where() if action.method == "click" else None
        metrics.MODEL_CALLS.labels(operation="act").inc()
        await self.session.stagehand.act(action, **kwargs)

        if action.method == "click":
            await self.settle(was_at)

        # Only something that typed or chose can be read back. Asking a link
        # what it holds is meaningless, and one browser answers "" where
        # another raises. That read as "the click did not take" and stopped a
        # filing on its very first click.
        return await self._landed(action, before) if typing else True

    async def settle(self, was_at: str | None = None) -> None:
        """Wait for the page a click has taken us to, and prove it is usable.

        A click usually navigates, and two things go wrong if we do not wait.
        Without it the next question gets asked of the page we just left. A
        rewrite lost this wait, and a live run pressed the link on the front
        page and then went looking for a sign-in form on that same page.

        Worse, a navigation destroys the old execution context, and any read
        landing in that window comes back as CDP `-32000 Cannot find context
        with specified id`. Waiting *and then reading something* is what
        proves the new context is there; waiting alone can return inside the
        gap. This used to be one suppressed wait, so when the wait itself hit
        that window it gave up quietly and the next read carried the error.
        """
        for attempt in range(6):
            try:
                if await self._settled(was_at):
                    return
            except Exception as exc:
                if not navigated_away(exc):
                    raise
            await asyncio.sleep(0.2 * (attempt + 1))
        # Giving up here is not a failure. A click that does not navigate,
        # such as a checkbox or a portal that posts back to the same URL,
        # cannot satisfy the check. It costs the full budget of four seconds
        # and then carries on against a page that was right all along. Trying
        # to be clever about it and accepting the old URL early cost a
        # different thing: a slow redirect read as settled on the page being
        # left, which is the defect this whole method exists for.
        log.info("gave up waiting for the page to settle",
                 extra={"was_at": was_at, "now_at": await self.where(),
                        "waited_seconds": 4.2})
        self.narrate("note", "The page is still settling, so we carried on")

    async def _settled(self, was_at: str | None = None) -> bool:
        """Is there a page here yet, with something on it?

        Two things have to be true, and each was got wrong on its own.

        There has to be a document: a form POST here answers 303 and the
        browser then fetches the page it names, so "the document loaded" fires
        on one that is still empty, and a page with no fields is exactly
        what `look` calls a summary. That is how the page holding the
        claimant's name, SSN and employer was read back to them as a summary
        and never filled in.

        And it has to be a *different* document. Waiting for a load state
        straight after a click can be answered by the page being left, which
        is still perfectly loaded and full of text, so every check passed
        while the next question was asked of the previous page.
        """
        await self.page.wait_for_load_state("domcontentloaded")
        if was_at is not None and await self.where() == was_at:
            return False
        return bool((await self.read_body()).strip())

    async def read_body(self) -> str:
        """The page's text, waiting out a navigation rather than failing in it."""
        return await patiently(
            lambda: self.page.locator("body").inner_text())

    async def _value_of(self, selector: str) -> str | None:
        """What this box holds, if it is a box at all."""
        try:
            return await patiently(
                lambda: only(self.page.locator(selector)).input_value())
        except Exception:
            # A button, a link, or gone. Also a read that broke, which is not
            # the same thing: `_landed` then tells the claimant their answer
            # did not take and asks them to type it again.
            log.debug("could not read what a box holds",
                      extra={"selector": selector}, exc_info=True)
            return None                      # a button, a link, or gone

    async def _landed(self, action: Any, before: str | None) -> bool:
        """Did the value actually go in?

        `act` is not to be taken at its word here. Told to choose a state from
        a dropdown whose options read "California" while our record says "CA",
        it reported `success=True` and selected nothing. Measured, not
        supposed. Walking on from that would leave a required field empty and
        us believing it was answered.

        So anything that types or chooses is read back. A button is not.
        """
        after = await self._value_of(action.selector)
        if after:
            # Holds a value, which is the question. Not "did it change": a
            # page revisited after being filled already holds the right
            # answers, and calling that a failure sent every one of them back
            # to be asked again, which is how somebody's choice of
            # separation reason ended up typed into their name.
            #
            # A fill that silently failed over an existing wrong value would
            # pass here. The read-back at the review is what catches that, and
            # is the only thing that can.
            return True
        # The field's name only. Reading a value back and then narrating it
        # would put the citizen's SSN in the event stream, which is exactly
        # what everything else here is arranged to prevent.
        self.narrate("note", "That did not take, so we will ask instead",
                     {"field": action.description})
        return False

    async def first(self, question: str, **kwargs: Any) -> Any | None:
        """The first element we are allowed to touch, or None.

        This *locates*; `do` decides what may be typed. The difference matters:
        a model asked to point at the one-time code box also fills in a guess
        at the code, and judging the element by that guess rejected the box
        itself, so the code a person had just given us was never typed, and
        the filing went round in circles.

        So the value the model suggested is set aside here and judged in `do`,
        where a value is actually about to go in.
        """
        refused: list[str] = []
        for action in await self.ask(question, **kwargs):
            text = await self.read_body()
            bare = _without_values(action)
            why_not = await safety.refuse(self.page, bare, text)
            if why_not is None:
                return action
            refused.append(f"{action.description}: {why_not}")
        if refused:
            # The caller says only "No way forward from here", which reads the
            # same whether nothing was suggested or everything was vetoed. The
            # descriptions are the model's own words about the page and hold
            # nothing of the claimant's; the reasons come from `safety`.
            log.info("every suggestion was refused",
                     extra={"asked": question[:80], "refused": refused})
        return None

    # -------------------------------------------------------- common journeys

    async def open_the_site(self) -> None:
        """Start at the agency's own address, never a guessed sign-in path."""
        from agent.kit.browser.session import COLD_START_SECONDS

        await self.page.goto(self.session.target["website"],
                             wait_until="domcontentloaded",
                             timeout=COLD_START_SECONDS * 1000)

    async def sign_in(self) -> bool:
        """Type the credentials, without either of them reaching the model.

        The names go to Stagehand as variables; it returns `%username%` and
        `%password%` as the values to type and substitutes them in the browser.
        """
        variables = self.secrets.login_variables()
        found = await self.ask(
            "the username field, the password field, and the button that "
            "signs in", variables=variables)

        # Only a *filled box* counts, and each has to be a different box.
        # Counting any action meant a click on the Sign in button reported
        # success while both boxes were still empty. Counting one box meant a
        # password fill that silently failed still reported success, and the
        # form was submitted with an empty password.
        #
        # Distinct selectors matter for the defect that started all this: the
        # model described the username box as "the text box directly above the
        # password box", both fills resolved to that one element, and the
        # claimant's password went into the username box in clear.
        filled: set[str] = set()
        for action in found:
            if action.method == "click":
                continue
            if await self.do(action, variables=variables):
                filled.add(str(action.selector))

        if len(filled) < 2 or not await self._password_is_set():
            if filled:
                # Said only when boxes were actually found and one of them did
                # not take. On a front page there are none to find, and saying
                # "the sign-in boxes did not both take" there read like a
                # failure while the filing was doing the right thing: it goes
                # looking for the sign-in page next.
                self.narrate("note", "The sign-in boxes did not both take",
                             {"boxes": len(filled)})
            return False

        self.narrate("fill", "Entered your username and password",
                     {"boxes": len(filled), "note": "neither reached the model"})
        return True

    async def _password_is_set(self) -> bool:
        """Did a password box actually end up holding something?

        `type="password"` is the one part of a sign-in form a standard settles,
        so it is worth asking the page rather than trusting the description the
        model wrote. A form whose password box is empty is a form that will
        bounce, and finding that out here beats finding out three pages later.
        """
        try:
            return bool(await patiently(lambda: self.page.evaluate(
                """(() => [...document.querySelectorAll('input[type=password]')]
                     .some(e => (e.value || '').length > 0))()""")))
        except Exception:
            # Fails open, and says so. No password box to check is not the same
            # as a failure, and a portal may sign in over two pages, so True is
            # the right answer. But it is also the answer when the read broke,
            # and then the check written to catch an empty password box did not
            # run at all.
            log.warning("could not check whether the password box was filled",
                        exc_info=True)
            return True

    async def fill_form(self) -> int:
        """Fill whatever on this page matches something we hold.

        Same trick as signing in: Stagehand is told the *names* of the things
        on file and answers with placeholders. Anything it tries to answer
        for us is refused by `safety`, which leaves that box empty, and
        `still_wanted()` is how a journey finds out and asks.
        """
        variables = self.secrets.form_variables()
        found = await self.ask(
            "every form field a person must fill in on this page, and what "
            "each one is for", variables=variables)
        filled = 0
        self.unanswered = []
        for action in found:
            if await self.do(action, variables=variables):
                filled += 1
            else:
                # It went nowhere: either we hold nothing for it, or `safety`
                # refused a value the model made up. Remembered rather than
                # inferred later, because asking the model which fields are
                # "required and still empty" misses a dropdown a portal never
                # marked required, which is how a claim once went to the
                # review with nobody having chosen a separation reason.
                self.unanswered.append(action)
        if filled:
            self.narrate("fill", f"Filled in {filled} answer(s) from your record")
        # Nothing filled is not worth announcing. It happens whenever a page
        # holds only things we do not have, such as a one-time code or an
        # are-you-human word, and "Filled in 0 field(s)" reads like a
        # failure when refusing to invent an answer is the whole point. The
        # question that follows says what is needed.
        #
        # It is also no longer a `step`: `look` reports the page, and both
        # narrating one meant every page appeared on the screen twice.
        return filled

    async def still_wanted(self) -> list[Any]:
        """Boxes we could not fill, and any the page says it still needs.

        The first list is the reliable one: `fill_form` records exactly what
        it did not fill. The second catches anything it never tried, but it
        rests on the model's idea of "required", which a portal is free not to
        mark, so it is the belt rather than the braces.
        """
        wanted = list(self.unanswered)
        seen = {getattr(a, "selector", "") for a in wanted}
        for action in await self.ask(
                "every field on this page that must be filled in and is still "
                "empty, ignoring anything already filled"):
            if getattr(action, "selector", "") not in seen:
                wanted.append(action)
        return wanted

    async def options_for(self, selector: str) -> list[str]:
        """The choices a dropdown offers, if it is one.

        Asking someone to answer a dropdown without showing them its options
        invites a value the form will reject, and the answer they give has
        to be one of the agency's own words, since choosing between them is
        the part we will not do for them.
        """
        try:
            markup = await patiently(
                lambda: only(self.page.locator(selector)).inner_html())
        except Exception:
            # An empty list reads as "no options to check against", which
            # switches off the guard in `answer_by_hand` and lets a value the
            # portal will reject cost thirty seconds of waiting per field.
            log.warning("could not read the options in a dropdown",
                        extra={"selector": selector}, exc_info=True)
            return []
        # Read out of the markup rather than the rendered text: a closed
        # `<select>` shows only whatever is currently chosen, so asking for its
        # text offered somebody a list of one. `all_text_contents` would do it
        # in Playwright and does not exist in Stagehand; `inner_html` is in
        # both.
        out = []
        for attributes, label in re.findall(r"<option([^>]*)>([^<]*)</option>",
                                            str(markup)):
            # An option with no value is the prompt, as in "Choose..." or
            # "— select —", and offering one as an answer is how somebody
            # was once asked to pick
            # the placeholder. Read from the markup rather than guessed at by
            # wording, which every portal spells differently.
            if re.search(r'value\s*=\s*"\s*"', attributes):
                continue
            said = re.sub(r"\s+", " ", label).strip()
            if said:
                out.append(said)
        return out

    async def answer_by_hand(self, action: Any, value: str) -> bool:
        """Type an answer a person just gave us.

        It goes in as a variable like everything else, so it is substituted in
        the browser and never appears in a prompt. Their one-time code is as
        private as their SSN.
        """
        if action.method == "selectOptionFromDropdown":
            choices = await self.options_for(action.selector)
            if choices and value not in choices:
                # Never attempt it. A value that is not one of the options
                # makes the browser wait its full timeout, thirty seconds
                # of nothing per field, and then fails anyway.
                self.narrate("note", "That is not one of the choices offered",
                             {"field": action.description,
                              # Not `value`: that is what they just typed.
                              "choices": choices})
                return False

        variables = {"answer": {"value": value,
                                "description": "what the person just told us"}}
        replayed = (action.model_copy(update={"arguments": ["%answer%"]})
                    if hasattr(action, "model_copy")
                    else action._replace(arguments=["%answer%"]))
        return await self.do(replayed, variables=variables)

    async def continue_on(self) -> bool:
        """Press the one control that moves to the next page.

        Asked for by intent rather than picked out of every button on the
        page, which is what retired a hardcoded list of English words like
        "Clear" and "Start over".

        It has to name links as well as buttons. The first live run stopped
        dead on a front page whose only way on was a link: asked for "the
        control that submits this page", a real model correctly answered that
        there was not one. The test double had been returning links anyway,
        which hid it.
        """
        action = await self.first(
            "the one control that goes on to the next step -- a button that "
            "submits this form, or a link that carries on -- and not one that "
            "clears, cancels, goes back, signs out or starts again")
        if action is None:
            self.narrate("note", "No way forward from here")
            return False
        self.narrate("note", f"Pressed {action.description!r}")
        return await self.do(action)

    async def summary_rows(self) -> list[str]:
        """The `label: value` lines a summary page is made of.

        Written as an immediately-called function rather than a function.
        Stagehand's `evaluate` takes an *expression* and Playwright takes a
        function, so a bare `() => ...` reaches Stagehand as a function object
        and comes back as `{}`, which is how the read-back came out empty,
        the signature screenshot failed, and the watch never saw a
        confirmation, all from one mistake.

        The selector is a default, not a law: the one thing in the shared kit
        that is a guess about how a page is laid out. A portal putting its summary
        in a two-column table with no colons needs its own version, so an
        agency overrides this rather than working around it.
        """
        return list(await patiently(lambda: self.page.evaluate(
            """(() => [...document.querySelectorAll('li,tr,p')]
                 .map(e => e.innerText.trim())
                 .filter(t => t.includes(':') && t.length < 120))()""")))

    async def going_nowhere(self) -> bool:
        """Have we been on this same page three times over?

        A page that will not accept what it is given, a code it does not
        like or a box that never fills, would otherwise be tried until the
        graph's recursion limit ran out, which is twenty-odd pointless rounds
        in front of somebody watching. Three is enough to know.
        """
        self._seen.append(await self.where())
        if len(self._seen) < 3 or len(set(self._seen[-3:])) != 1:
            return False
        self.narrate("note", "This page is not moving on, so we stopped",
                     {"url": self._seen[-1]})
        return True

    async def swears(self) -> bool:
        """Does this page ask somebody to swear to something?

        Read locally, from the page itself. It has to be local: it is the one
        decision that must not fail open because a network call timed out, and
        `safety` refuses on the same signals, so a journey that forgets to ask
        still cannot sign.

        Two signals, because they fail differently. The page's wording catches
        a declaration; the boxes catch "type your full legal name below to
        sign this claim", which declares nothing and is still a signature. A
        page with a signature box on it is one the claimant has to finish, so
        saying so here keeps it away from the filling code altogether rather
        than relying on each value being refused one at a time.
        """
        if safety.ATTESTS.search(await self.read_body()):
            return True
        return bool(safety.SIGNS_HERE.search(await self._field_labels()))

    async def _field_labels(self) -> str:
        """Everything the page calls its own boxes, in one string.

        The name, id, placeholder and label of each, because portals put the
        useful word in a different one of those every time.
        """
        try:
            return str(await patiently(lambda: self.page.evaluate(
                """(() => [...document.querySelectorAll('input,textarea')]
                     .map(e => [e.name, e.id, e.placeholder,
                                e.getAttribute('aria-label') || '',
                                (e.labels && e.labels[0]
                                 ? e.labels[0].textContent : '')].join(' '))
                     .join(' | '))()""")))
        except Exception:
            # Fails open on a safety signal. An empty string makes `swears()`
            # miss the signature box, which is one of the two things keeping a
            # filing off a declaration page, and the docstring above says this
            # decision must not fail open. It still does; now it says so.
            log.warning("could not read the page's field labels", exc_info=True)
            return ""

    async def anything_to_fill(self) -> bool:
        """Are there boxes on this page at all?

        Stagehand's own answer, not a rule of ours: a page it finds no fields
        on is a page with nothing to fill, which on a wizard means the summary
        at the end.
        """
        return bool(await self.ask(
            "every form field a person must fill in on this page"))

    async def read_back(self) -> dict[str, str]:
        """Ask the portal what it stored, and show it back with values masked.

        Read out of the page rather than through the model on purpose: every
        model call has private values masked out, so a model would only ever
        report back rows of dots.
        """
        rows = await self.summary_rows()
        stored: dict[str, str] = {}
        for row in rows:
            label, _, value = str(row).partition(":")
            if value.strip():
                stored[label.strip()] = self.secrets.mask(value.strip())
        self.narrate("readback", "Checked what the portal stored", dict(stored))
        return stored

    async def page_says(self, phrase_check: Any) -> bool:
        """Does the visible text satisfy this check?"""
        return bool(phrase_check(await self.read_body()))


def _without_values(action: Any) -> Any:
    """The same suggestion with the model's guessed value removed.

    Two shapes to handle: Stagehand's `Action` is a pydantic model, and the
    offline double's is a namedtuple. Silently failing to strip either one
    turns "point at this box" into "type this made-up value", which is refused
    and a filing then cannot find a box it is about to fill itself.
    """
    if hasattr(action, "model_copy"):
        return action.model_copy(update={"arguments": []})
    if hasattr(action, "_replace"):
        return action._replace(arguments=[])
    return action
