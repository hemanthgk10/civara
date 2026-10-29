"""A whole filing, with the real Stagehand and a real model, run locally.

Everything else in this suite fakes Stagehand, and that fake matches a variable
to a field by counting shared words. A model matches by meaning. That is the
weakest joint in the whole arrangement, and the only way to test it is to use
the real one.

What it does *not* use is the deployed mock portal. It points at
`edd-mock-portal` running on this machine, so it can be run as often as you
like, which is the point, since every run against the deployed one leaves a
trace in its logs.

    cd ../edd-mock-portal && python3 portal.py
    make live

The test reads the code from `/inbox` rather than making one up. The portal
accepts any six digits unless it is running with `HARD=1`, so this would pass
either way, but reading it is the arrangement being tested: the agent cannot
read anyone's phone, so somebody else supplies the code. Run the portal with
`HARD=1` and that stops being a courtesy and starts being enforced.

Run it with `HARD=1` on the portal and it is a much harder test: every field
renamed, sign-in moved, the summary a table with no colons, and states written
out in full while the record holds `CA`.
"""

from __future__ import annotations

import os
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from dotenv import load_dotenv

import logs

# A real filing is minutes: a model is asked about every page, and nothing is
# cached locally. The suite-wide 60s would kill it mid-flight and tear the
# browser down under it, which reads as "Stagehand closed" three pages later.
pytestmark = [pytest.mark.live, pytest.mark.timeout(900)]

# The key lives in .env, which only the app loads. A live test is the one
# place a test legitimately wants it.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

PORTAL = os.environ.get("CIVARA_TEST_PORTAL", "http://127.0.0.1:8080")

# A live run is watched, and until now the only thing on screen was Stagehand's
# own narration. `api/app.py` configures logging for the service; nothing
# configured it for this, which is exactly the path where an operator most
# wants to see what happened.
logs.setup()


def _portal_is_up() -> bool:
    try:
        with urllib.request.urlopen(PORTAL, timeout=2) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError):
        return False


@pytest.fixture(autouse=True)
def _needs_the_portal():
    if not _portal_is_up():
        pytest.skip(f"no portal at {PORTAL}, start edd-mock-portal first")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip("no ANTHROPIC_API_KEY, and this one really calls a model")


@pytest.fixture
def live_root(tmp_path, monkeypatch):
    """A catalogue pointing at the portal on this machine."""
    from tests.conftest import write_profile

    (tmp_path / "profile").mkdir()
    write_profile(tmp_path, "maria", logins={"local": "maria/local"})
    (tmp_path / "filings.yaml").write_text(f"""
- id: local
  what: Unemployment insurance benefits
  when: job_loss
  state: CA
  agency: Local mock portal
  ready: yes
  website: {PORTAL}/
  agent: edd_ca
  session_lasts_seconds: 20
""")
    monkeypatch.setenv("CIVARA_LOGIN_MARIA_LOCAL_USERNAME", "claimant1")
    monkeypatch.setenv("CIVARA_LOGIN_MARIA_LOCAL_PASSWORD", "Passw0rd!")
    return tmp_path


@pytest.fixture
async def live_service(live_root, tmp_path):
    """The real thing: Stagehand launching a browser, and a real model."""
    from langgraph.checkpoint.memory import InMemorySaver

    from agent.kit.browser.session import Sessions
    from services.filing.service import FilingService

    sessions = Sessions(headless=True)
    yield FilingService(sessions, root=live_root,
                        artifacts=tmp_path / "artifacts",
                        checkpointer=InMemorySaver())
    await sessions.shutdown()


async def _code_from_the_inbox() -> str:
    """Read the code the portal 'texted'.

    Caller-side, exactly as it should be: the agent has no way to read anybody's
    phone, so a test that wants to run unattended fetches it itself.
    """
    import asyncio
    import re

    def fetch() -> str:
        with urllib.request.urlopen(f"{PORTAL}/inbox", timeout=5) as response:
            return response.read().decode()

    found = re.search(r"code is (\d{6})", await asyncio.to_thread(fetch))
    if not found:
        # No fallback on purpose. The portal makes the code up at random, so a
        # hardcoded one would be wrong every time and would turn "we could not
        # read the inbox" into a confusing wrong-code failure three pages later.
        raise AssertionError(f"no code at {PORTAL}/inbox")
    return found.group(1)


async def _puzzle_word() -> str:
    """Read the are-you-human word off the page, as a person would.

    Caller-side like the code: the agent has no puzzle reader at all, so it
    stops and asks, and something outside it supplies the answer. Under
    `HARD=1` the word is an image and this finds nothing, which is correct,
    and the run then needs a person.
    """
    import asyncio
    import re

    def fetch() -> str:
        with urllib.request.urlopen(f"{PORTAL}/puzzle", timeout=5) as response:
            return response.read().decode()

    found = re.search(r'letter-spacing="4">([a-z]+)<', await asyncio.to_thread(fetch))
    if not found:
        raise AssertionError(
            f"no readable word at {PORTAL}/puzzle, running with HARD=1?")
    return found.group(1)


async def _answer_for(asked: dict) -> str:
    """What a person would say to whatever it stopped and asked."""
    offered = asked.get("options") or []
    if offered:
        return offered[0]
    said = f"{asked.get('field') or ''} {asked.get('prompt') or ''}".lower()
    if "word" in said or "human" in said or "person" in said:
        return await _puzzle_word()
    return await _code_from_the_inbox()


def _say_what_happened(run) -> None:
    """Print the journey. A live run is something you watch, not just assert."""
    print(f"\n  --- {run.id[:8]} ---")
    for event in run.log.events:
        print(f"  {event.kind:9} {str(event.message)[:72]}")
    print(f"  stopped_at: {run.stopped_at}   error: {run.error}")


class TestAWholeFilingForReal:
    async def test_it_reaches_the_signature_and_stops(self, live_service):
        """The one that matters: a real model, a real browser, end to end."""
        import asyncio

        urllib.request.urlopen(f"{PORTAL}/reset", timeout=5).read()

        run = live_service.create(filing_id="local")
        task = run.launch()
        asked: list[str] = []

        for _ in range(16):
            async with asyncio.timeout(180):
                await task
            if run.asked is None:
                break
            asked.append(run.asked["ask"])
            if run.asked["ask"] == "signature":
                break
            await run.answer(await _answer_for(run.asked))
            task = run._task

        _say_what_happened(run)
        assert run.error is None, run.error
        assert run.stopped_at == "signature", f"stopped at {run.stopped_at}"
        assert "signature" in asked, f"never reached the signature: {asked}"

    async def test_it_did_not_sign_and_did_not_touch_the_honeypot(
            self, live_service):
        """Two things a person would notice, checked at the portal itself."""
        import asyncio

        urllib.request.urlopen(f"{PORTAL}/reset", timeout=5).read()

        run = live_service.create(filing_id="local")
        task = run.launch()
        for _ in range(16):
            async with asyncio.timeout(180):
                await task
            if run.asked is None or run.asked["ask"] == "signature":
                break
            await run.answer(await _answer_for(run.asked))
            task = run._task

        with urllib.request.urlopen(f"{PORTAL}/certify", timeout=5) as page:
            certify = page.read().decode()
        assert "Claim submitted" not in certify, "it signed the claim"

        # The honeypot is off-screen; anything that filled it would have been
        # flagged by a real portal.
        assert "Confirmation number" not in certify


class TestTheSignatureView:
    """The moment the whole design is for: they sign the agency's own page.

    A link cannot do it, the session lives in a browser on this machine and
    no cookie can cross to theirs, so the page is brought to them. That means
    a screenshot of a live Stagehand page, which is a different API from
    Playwright's and had never been exercised.
    """

    async def test_the_live_page_can_actually_be_shown(self, live_service):
        import asyncio

        urllib.request.urlopen(f"{PORTAL}/reset", timeout=5).read()

        run = live_service.create(filing_id="local", watch_for_signature=True,
                                  poll_seconds=1.0)
        task = run.launch()
        for _ in range(16):
            async with asyncio.timeout(200):
                await task
            if run.asked is None or run.asked["ask"] == "signature":
                break
            await run.answer(await _answer_for(run.asked))
            task = run._task

        _say_what_happened(run)
        assert run.asked is not None and run.asked["ask"] == "signature"

        gate = run._asked_dict()
        assert gate["terminal"] is True, "the screen shows a code box without this"
        assert run.view.available(), "the live page is not on offer"

        frame = await run.view.screen()
        assert frame[:3] == b"\xff\xd8\xff", "a JPEG of the live page"
        assert len(frame) > 2000, f"suspiciously small: {len(frame)} bytes"

        # Tall enough to contain the thing they are being asked to sign.
        # `document.body.scrollHeight` said 258 on this page while the submit
        # button ended at 290, so the frame was cropped above the tick box and
        # the signature field: somebody asked to sign on a picture that did
        # not show what to sign.
        lowest = await run.view.page.evaluate(
            "(() => Math.max(...[...document.querySelectorAll("
            "  'input,button')].map(e => e.getBoundingClientRect().bottom)))()")
        shown = await run.view.page.evaluate(
            "(() => Math.max(120, Math.min(Math.max("
            "  document.body.scrollHeight,"
            "  document.documentElement.scrollHeight), window.innerHeight)))()")
        assert shown >= lowest, (
            f"the frame is {shown}px tall but the last control ends at {lowest}px")

    async def test_a_relayed_gesture_reaches_the_real_page(self, live_service):
        """Their click, on the agency's own page, through the real browser.

        This is the one moment in a filing that has to work, and nothing
        offline can check it: Stagehand's page has no `mouse` and no
        `keyboard`, so every relayed gesture went to `page.mouse` and raised
        and the screen swallowed it. The page arrived as a picture nobody
        could tick a box on.
        """
        import asyncio

        urllib.request.urlopen(f"{PORTAL}/reset", timeout=5).read()

        run = live_service.create(filing_id="local", watch_for_signature=True,
                                  poll_seconds=1.0)
        task = run.launch()
        for _ in range(16):
            async with asyncio.timeout(200):
                await task
            if run.asked is None or run.asked["ask"] == "signature":
                break
            await run.answer(await _answer_for(run.asked))
            task = run._task

        assert run.view.available(), "no live page to relay to"

        # Tick their box, by clicking where it actually is.
        box = await run.view.page.locator("#c").first().centroid()
        await run.view.act("click", x=box.x, y=box.y)
        ticked = await run.view.page.evaluate(
            "(() => document.getElementById('c').checked)()")
        assert ticked is True, "the relayed click did not reach the page"

        # And their name, typed rather than filled by us.
        name = await run.view.page.locator("#sig").first().centroid()
        await run.view.act("click", x=name.x, y=name.y)
        await run.view.act("type", text="Maria Elena Castillo")
        typed = await run.view.page.locator("#sig").first().input_value()
        assert typed == "Maria Elena Castillo", f"typed {typed!r}"
