"""Stopping for a person, and carrying on when they answer.

A filing no longer takes a callback. It *returns* when it needs somebody
LangGraph's `interrupt`, and is started again with their answer, so these
drive it in a loop. `drive` in conftest does the whole journey; `drive_to`
stops on the one a test cares about.
"""

from __future__ import annotations

import asyncio

import pytest

from agent.agents.edd_ca import REVIEW_OK, REVIEW_WRONG
from agent.kit.journey.safety import only
from services.filing.run import Status
from tests.conftest import drive


async def wait_until(predicate, timeout: float = 30.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.05)


async def drive_to(run, ask: str, answers: dict | None = None):
    """Run the filing until it stops for `ask`, and hand back what it asked.

    A filing parks more than once, the texted code comes before the review
    so a test that wants a particular stop has to get past the earlier ones.
    """
    await drive(run, answers, stop_at=ask)
    return run.asked


class TestParking:
    async def test_run_parks_on_the_ambiguous_dropdown_and_resumes(
            self, service):
        """Their words match no option. That is a stop, not a guess."""
        run = service.create(filing_id="fixture")

        await drive_to(run, "field")
        assert run.status is Status.needs_human
        assert "Laid off (lack of work)" in run.asked.get("options") or []

        await run.answer("Laid off (lack of work)")
        await drive(run)

        assert run.status is Status.needs_human      # now at the signature
        assert run.stopped_at == "signature"
        assert len(run.steps) >= 1

    async def test_answering_a_run_that_is_not_waiting_is_refused(self, service):
        run = service.create(filing_id="fixture")
        with pytest.raises(RuntimeError, match="not waiting"):
            await run.answer("anything")

    async def test_the_selected_option_reaches_the_portal(self, service):
        run = service.create(filing_id="fixture")
        await drive_to(run, "field")
        await run.answer("Quit")
        await drive(run)

        # Asserted at the portal rather than in our own notes: what matters
        # is that their choice was the one submitted.
        from tests.conftest import STORED

        assert STORED.get("reason") == "Quit"


class TestWhoAnswersTheCode:
    """The agent asks. Who answers is the caller's business.

    It used to open a second tab, navigate to the mock's stand-in inbox, and
    scrape the code out of it, guarded by a `_may_read_inbox` check that
    consulted a `code_goes_to` field in the agency catalogue. Three things
    wrong with that: it cannot work anywhere real, so it existed only for
    demos; a capability needing a guard to be safe is one worth not having;
    and it had already caused the bug where a test inbox counted as
    permission and they never saw their own code.

    Now nothing on the server knows a mailbox exists.
    """

    async def test_the_user_is_always_asked(self, service):
        run = service.create(filing_id="fixture")

        gate = await drive_to(run, "otp")
        assert not gate.get("options"), "they type it, they do not pick it"

        fetched = [e for e in run.log.events
                   if "inbox" in str(e.data.get("note", ""))]
        assert not fetched, "the agent did not go and get it"

        await run.answer("447126")
        await drive(run)
        assert run.stopped_at in ("signature", "correction")

    async def test_the_code_they_give_reaches_the_portal(self, service):
        from tests.conftest import STORED

        run = service.create(filing_id="fixture")
        await drive_to(run, "otp")
        await run.answer("447126")
        await drive(run)

        assert STORED.get("code") == "447126"

    async def test_an_unattended_caller_supplies_its_own(
            self, service, portal):
        """What an unattended run actually is: somebody who knows where their
        own test mailbox is. The knowledge is caller-side, not agent-side."""
        from tests.conftest import STORED

        run = service.create(filing_id="fixture")
        await drive(run)

        assert run.status is not Status.failed, run.error
        assert STORED.get("code") == "447126", "read by the caller, not the agent"
        assert run.stopped_at == "signature"

    async def test_the_catalogue_says_nothing_about_codes(self, service):
        """The fields are gone from the dataclass, so they cannot come back by
        somebody filling them in again."""
        from services.catalog import Filing

        assert "test_inbox" not in Filing.__dataclass_fields__
        assert "code_goes_to" not in Filing.__dataclass_fields__


class TestSignIn:
    """The credentials reach the boxes they were meant for.

    This is the assertion that was missing. Matching a proposal by its prose
    picked the *username* box for the password: the model had described it as
    "the text box directly above the password box". Both fills went to the same
    element, their password in the username box, the password box empty. The
    fixture accepts any POST and redirects, so 138 tests passed over it. The fix
    was to match on the element's role instead, which is a standard rather than
    a sentence.
    """

    async def test_each_credential_lands_in_its_own_box(
            self, service):
        from tests.conftest import STORED

        run = service.create(filing_id="fixture")
        await drive(run)

        assert STORED.get("username") == "claimant1"
        assert STORED.get("password") == "Passw0rd!"

    async def test_it_still_lands_when_the_boxes_are_renamed(
            self, service):
        """By role, not by name and not by wording."""
        from tests.conftest import NAMES, STORED

        NAMES.update(user_field="email_address", pass_field="pwd")

        run = service.create(filing_id="fixture")
        await drive(run)

        assert STORED.get("email_address") == "claimant1"
        assert STORED.get("pwd") == "Passw0rd!"


class TestNobodyAnswers:
    """A filing nobody comes back to still lets its browser go.

    Only the signature had a deadline, and the code gate is the *first* stop
    every filing reaches, so an unanswered filing held a Chromium and a
    signed-in portal session for the life of the process, one per abandoned
    claim, with `POST /runs` needing no authentication to make more.
    """

    async def test_an_unanswered_gate_gives_up_and_lets_the_browser_go(
            self, service, sessions):
        run = service.create(filing_id="fixture", session_seconds=1)
        await drive_to(run, "otp")
        assert sessions.count == 1, "a browser is open while it waits"

        await wait_until(lambda: run.finished, timeout=20.0)

        assert run.stopped_at == "session expired"
        assert run.status is Status.failed
        assert sessions.count == 0, "the browser was never handed back"
        assert run.confirmation is None, "nothing was filed"

    async def test_a_filing_given_up_on_stops_offering_an_answer_box(
            self, service):
        """It said it had ended and went on describing an answerable gate.

        `GET /runs/{id}` still returned the code gate, the screen still drew
        the box, and posting the code somebody had just found resumed the
        graph against a browser that had already been handed back, so they
        were shown a raw Stagehand error for answering the question they were
        asked.
        """
        run = service.create(filing_id="fixture", session_seconds=1)
        await drive_to(run, "otp")
        await wait_until(lambda: run.finished, timeout=20.0)

        assert run.asked is None
        assert not run.waiting
        assert run.snapshot()["gate"] is None
        with pytest.raises(RuntimeError, match="finished"):
            await run.answer("447126")

    async def test_answering_in_time_cancels_the_deadline(self, service):
        """The clock must not go off on a filing that carried on."""
        run = service.create(filing_id="fixture", session_seconds=2)
        await drive_to(run, "otp")
        await run.answer("447126")
        await drive(run)

        assert run.stopped_at != "session expired"


class TestSignatureStop:
    async def test_it_stops_at_the_signature_rather_than_signing(
            self, service):
        run = service.create(filing_id="fixture")
        await drive(run)

        assert run.stopped_at == "signature"
        assert run.status is Status.needs_human
        gates = [e for e in run.log.events if e.kind == "gate"]
        assert gates[-1].data["kind"] == "signature"
        assert run.asked["ask"] == "signature", "it rests there, unanswered"


class TestReview:
    """They are asked before it goes to a signature, and can fix what's wrong."""

    async def test_the_filing_stops_for_them_to_check_the_readback(
            self, service):
        run = service.create(filing_id="fixture")

        await drive_to(run, "review")
        assert run.readback, "they are shown what the portal stored"
        assert run.status is Status.needs_human

        await run.answer(REVIEW_OK)
        await drive(run)
        assert run.stopped_at == "signature"

    async def test_an_answer_we_never_offered_is_refused(
            self, service):
        """And the filing stays parked, rather than stopping on it.

        This used to assert that "mmm not sure" *stopped* the filing, because
        the review branch treated any unrecognised string as "something is
        wrong". Fail-closed was right; reading it as a rejection was not
        somebody's claim should not end because a stale client sent a string we
        renamed. The gate refuses it and keeps waiting.
        """
        run = service.create(filing_id="fixture")

        await drive_to(run, "review")
        with pytest.raises(ValueError, match="not one of the answers offered"):
            await run.answer("mmm not sure")

        assert run.waiting, "the filing should still be waiting"
        assert run.confirmation is None

        # And a real answer still works, from the same parked gate.
        await run.answer(REVIEW_WRONG)
        await drive(run)
        assert run.stopped_at == "correction"
        assert run.status is Status.needs_human
        assert run.confirmation is None

    async def test_only_yes_walks_on_towards_a_signature(
            self, service):
        """Fail closed: the signature is reached only on an explicit yes."""
        run = service.create(filing_id="fixture")

        await drive_to(run, "review")
        await run.answer(REVIEW_WRONG)
        await drive(run)

        assert run.stopped_at == "correction"
        assert run.confirmation is None

    async def test_no_sensitive_value_appears_in_the_narration(
            self, service):
        """The primary guarantee is that values never travel. This is the check."""
        run = service.create(filing_id="fixture")
        await drive(run)

        text = " ".join(f"{e.message} {e.data}" for e in run.log.events)
        assert "123-45-6789" not in text          # their SSN
        assert "Passw0rd!" not in text            # the portal password
        assert "claimant1" not in text


class TestSignature:
    """They sign the agency's own page, in the session the agent authenticated.

    A link cannot do this: the session lives in a browser on the server and no
    cookie can cross to theirs. So the page is shown to them and their clicks are
    relayed to it, which means the relay itself has to be tested, not assumed.
    """

    async def test_the_live_page_is_offered_only_when_it_is_the_question(
            self, service):
        """Shown when we are asking about something on it, and not otherwise.

        A box we could not fill and the signature are both questions about
        what is on screen, an are-you-human word is printed on the page
        and asking somebody to answer that without showing it to them is a
        guessing game. The review is not such a question: the answers are read
        back in our own words, so the page stays shut.
        """
        run = service.create(filing_id="fixture", watch_for_signature=True,
                             poll_seconds=0.3)

        await drive_to(run, "field")
        assert run.view.available(), "we are asking about a box on this page"

        await run.answer("Laid off (lack of work)")
        await drive_to(run, "review")
        assert not run.view.available(), "not a general remote control"
        with pytest.raises(RuntimeError, match="no live page"):
            await run.view.screen()

        await run.answer(REVIEW_OK)
        await wait_until(run.view.available, timeout=30.0)

        frame = await run.view.screen()
        assert frame[:3] == b"\xff\xd8\xff", "a JPEG of the live page"

        # Nobody signs, so the watch times out and closes the page. Waited on
        # separately: the watch runs alongside the filing now, so that the live
        # page is on offer *during* it rather than only after it gave up.
        await run._watching
        assert not run.view.available(), "gone once the page is closed"
        assert run.stopped_at == "signature", "that is where it got to"
        assert [e for e in run.log.events if e.kind == "expired"]
        # Not `needs_human`. Nothing set a status on this path, so a run whose
        # browser is shut and whose portal session has lapsed kept reporting
        # the resting state that means a person can still act through us
        # and was counted under that label too.
        assert run.status is Status.failed
        assert run.error and "lapsed" in run.error
        assert run.asked is None

    async def test_the_relayed_click_signs_it_and_the_confirmation_is_captured(
            self, service):
        run = service.create(filing_id="fixture", watch_for_signature=True,
                             poll_seconds=0.3)

        await drive_to(run, "field")
        await run.answer("Laid off (lack of work)")
        await drive_to(run, "review")
        await run.answer(REVIEW_OK)
        await wait_until(run.view.available, timeout=30.0)

        # Their actual gesture: a click at a coordinate on the page they are
        # shown. `get_by_role` and `bounding_box` are Playwright's; Stagehand
        # gives a locator a `centroid`, which is the point we wanted anyway.
        button = only(run.view.page.locator("button[type=submit]"))
        point = await button.centroid()
        await run.view.act("click", x=float(point.x), y=float(point.y))

        # The watch is what notices the confirmation, so wait on the watch.
        await run._watching
        assert run.confirmation == "E89FC3AD47"
        assert run.stopped_at == "submitted"
        assert run.status is Status.done
        assert run.submitted_at is not None
        filed = [e for e in run.log.events if e.kind == "submitted"]
        assert filed and filed[0].data["confirmation"] == "E89FC3AD47"

    async def test_an_unknown_action_is_refused(self, service):
        run = service.create(filing_id="fixture", watch_for_signature=True,
                             poll_seconds=0.3, session_seconds=3)
        await drive_to(run, "field")
        await run.answer("Laid off (lack of work)")
        await drive_to(run, "review")
        await run.answer(REVIEW_OK)
        await wait_until(run.view.available, timeout=30.0)

        with pytest.raises(ValueError, match="unknown action"):
            await run.view.act("navigate", url="https://example.com")

        await drive(run)


class TestSignatureSafety:
    """The agent must not be able to sign, however the page is worded.

    Found in review: the whole invariant rested on `"certif" in page.title()`.
    Rename the page and the agent pressed the button. Worse, the next pass
    classified the certification page as an ordinary form, it has a checkbox
    and a text input labelled "Type your full legal name as your signature"
    so the agent could type their name into the signature field before submitting.
    """

    async def test_it_stops_even_when_the_page_is_not_called_certification(
            self, service):
        from tests.conftest import CERTIFY, STORED

        CERTIFY.update(title="Sign and submit — Fixture",
                       heading="Sign and submit")

        run = service.create(filing_id="fixture")
        await drive(run)

        assert run.stopped_at == "signature", "it must still stop"
        assert run.status is Status.needs_human
        assert STORED.get("_signed") is None, "it signed their claim"
        assert run.confirmation is None

    async def test_it_never_types_a_signature(self, service):
        from tests.conftest import CERTIFY

        CERTIFY.update(title="Sign and submit — Fixture",
                       heading="Sign and submit")

        run = service.create(filing_id="fixture")
        await drive(run)

        from tests.conftest import STORED

        # Not merely unsubmitted, untyped. `safety` refuses the declaration
        # page, and says so, which is what this reads.
        assert "signature" not in STORED, "it typed a signature"
        assert "_signed" not in STORED, "it submitted the claim"
        # No refusal is narrated, and that is the improvement: `look` sends a
        # declaration page to the signature before anything tries to fill it,
        # so there is nothing to refuse. `safety` is the second layer, and
        # tests/test_safety.py is where it is exercised directly.
        assert run.stopped_at == "signature"

    async def test_the_ordinary_wording_still_stops(self, service):
        from tests.conftest import STORED

        run = service.create(filing_id="fixture")
        await drive(run)
        assert run.stopped_at == "signature"
        assert STORED.get("_signed") is None


class TestSignInTravels:
    """The agent is not told where the door is, or what the boxes are called.

    It used to be: `/login`, `[name="username"]`, `[name="password"]`
    three literals that worked on one portal, under a catalogue promising it
    never said what to click. These rename the portal's fields and assert the
    filing still gets in.
    """

    async def test_it_signs_in_when_the_fields_are_named_differently(
            self, service):
        from tests.conftest import NAMES

        NAMES.update(user_field="email_address", pass_field="pwd")

        run = service.create(filing_id="fixture")
        await drive(run)

        assert run.status is not Status.failed, run.error
        assert run.stopped_at == "signature"
        assert any("Entered your username and password" in e.message
                   for e in run.log.events)

    async def test_it_finds_the_sign_in_page_from_the_front_page(
            self, service):
        """The catalogue gives a website, never a sign-in path. The fixture
        keeps its form at /signin behind a link, so anything that starts
        assuming /login again fails here."""
        run = service.create(filing_id="fixture")
        await drive(run)

        visited = [e.data.get("url", "") for e in run.log.events
                   if e.kind == "step"]
        assert not any("/login" in u for u in visited), visited
        assert run.stopped_at == "signature"

class TestTheCodePageTravels:
    """`[name="code"]` and `[name="answer"]` used to be in the filing loop.

    Nothing replaced them with a better guess. What replaced them is a rule
    with no wording in it at all: one empty box that nothing in their record
    fits is a box only they can fill. These rename the portal's code field,
    its label and its heading, every string the old code could have keyed
    on, and assert the filing still gets past it.
    """

    async def test_it_handles_a_code_page_that_calls_itself_nothing_familiar(
            self, service):
        from tests.conftest import NAMES

        NAMES.update(code_field="tk_2fa", code_label="Security PIN",
                     code_heading="Confirm it is you")

        run = service.create(filing_id="fixture")
        await drive(run)

        assert run.status is not Status.failed, run.error
        assert run.stopped_at == "signature"

    async def test_it_asks_in_words_the_person_can_act_on(self, service):
        """Two different jobs, and the wording differs on purpose.

        CA's agent knows its portal texts a code, so it says so plainly. For
        anything it does *not* know about, a box the record has nothing for
        it quotes the portal's own label, because that is the only thing
        that travels to a page nobody anticipated.
        """
        from tests.conftest import NAMES

        NAMES.update(code_field="tk_2fa", code_label="Security PIN",
                     code_heading="Confirm it is you")
        asked: list[dict] = []

        task = run = service.create(filing_id="fixture")
        task = run.launch()
        for _ in range(14):
            await task
            if run.asked is None:
                break
            asked.append(dict(run.asked))
            if run.asked.get("ask") == "signature":
                break          # nobody answers that one on their behalf
            offered = run.asked.get("options") or []
            await run.answer(offered[0] if offered else "447126")
            task = run._task

        code_ask = next(a for a in asked if a["ask"] == "otp")
        assert "code" in code_ask["prompt"].lower()

        field_asks = [a for a in asked if a["ask"] == "field"]
        assert field_asks, "nothing was asked about a box we could not fill"
        assert any(a.get("field") for a in field_asks), \
            "a generic ask must name the portal's own label"

    async def test_the_code_reaches_the_portal(self, service, portal):
        """Renamed, and still typed into the right box, not merely skipped."""
        from tests.conftest import NAMES, STORED

        NAMES.update(code_field="tk_2fa", code_label="Security PIN",
                     code_heading="Confirm it is you")

        run = service.create(filing_id="fixture")
        await drive(run)

        assert STORED.get("tk_2fa") == "447126", STORED
