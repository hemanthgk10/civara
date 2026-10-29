"""Contracts that cross a boundary, where nothing else would notice a drift.

The event and gate vocabularies are written in Python and consumed in JavaScript.
Nothing at runtime complains when the two disagree: the browser just stops
reacting to an event it was never told about, which looks like a UI bug weeks
later rather than a broken contract now.

A review found exactly that already: a comment on `Event.kind` listing nine
kinds, thirteen actually emitted, and a third list retyped in `client.js`. These
tests make the Python enums the single source and hold the client to them.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from agent.kit.journey.steps import ASKS
from services.filing.events import Kind

ROOT = Path(__file__).resolve().parent.parent
CLIENT = ROOT / "web" / "client.js"
# The gate vocabulary is consumed in two places: the client renders the cards,
# the companion screen writes what Civara says about them. Both are part of the
# contract, so both are checked.
SCREEN = ROOT / "web" / "index.html"


def browser_source() -> str:
    return CLIENT.read_text() + "\n" + SCREEN.read_text()


def gate_kinds_branched_on() -> set[str]:
    """Every gate kind the browser has a branch for, in either file."""
    return set(re.findall(r'\b[dg]\.kind\s*===\s*"([a-z_]+)"', browser_source()))


def keys_the_client_reads(prefix: str) -> set[str]:
    """Every `d.<name>` the client takes off a payload.

    Reading, not comparing. The tests below used to harvest only
    `d.kind === "..."` equality checks, which meant the field could be renamed
    at the point it is *read* and every one of them still passed, and that
    rename is the exact drift this file exists for.
    """
    return set(re.findall(rf"\b{prefix}\.([a-z_]+)\b", CLIENT.read_text()))


def js_array(name: str) -> list[str]:
    """Read a `var NAME = [...]` literal out of the client."""
    source = CLIENT.read_text()
    match = re.search(rf"var\s+{name}\s*=\s*(\[[^\]]*\])", source, re.S)
    assert match, f"{name} not found in client.js"
    return ast.literal_eval(match.group(1).replace("\n", " "))


class TestEventKinds:
    def test_the_client_listens_for_every_kind_we_emit(self):
        missing = set(Kind) - set(js_array("KINDS"))
        assert not missing, (
            f"client.js ignores {sorted(m.value for m in missing)}, and those "
            f"events reach the browser and nothing reacts")

    def test_the_client_does_not_listen_for_kinds_we_never_emit(self):
        extra = set(js_array("KINDS")) - {k.value for k in Kind}
        assert not extra, (
            f"client.js waits for {sorted(extra)}, which nothing emits")

    def test_every_emitted_string_is_a_real_kind(self):
        """An agent narrates with bare strings, so every one must name a Kind.

        `agent/` says `self.narrate("step", ...)` rather than importing this
        package's enum, and the run coerces at the boundary. That raises on a
        typo, but only in a branch the suite happens to reach, which is what
        this covers instead.
        """
        emitted: set[str] = set()
        for path in (ROOT / "src").rglob("*.py"):
            emitted |= set(re.findall(
                r"\b(?:emit\w*|narrate)\(\s*[\"']([a-z_]+)[\"']",
                path.read_text()))
        unknown = emitted - {k.value for k in Kind}
        assert not unknown, (
            f"emitted as strings but not in Kind: {sorted(unknown)}")
        assert emitted, "found no narration at all, has the pattern changed?"


class TestGateKinds:
    def test_the_browser_only_branches_on_real_gate_kinds(self):
        unknown = gate_kinds_branched_on() - set(ASKS)
        assert not unknown, (
            f"the browser branches on gate kinds that cannot occur: "
            f"{sorted(unknown)}")

    def test_the_citizen_facing_gates_are_all_handled_somewhere(self):
        """Everything a filing can stop for must say something to a person.

        `ASKS` is the shared vocabulary, so this fails the moment an agent
        starts asking for something the screen has no words for.
        """
        handled = gate_kinds_branched_on()
        expected = set(ASKS)
        assert handled == expected, (
            "a gate they can be stopped by has no copy written for it")
        # The attestation card is chosen by `terminal`, not by name, because it
        # is the one gate that is not answered but performed.
        assert "terminal" in browser_source()


class TestStatusVocabulary:
    def test_the_browser_only_branches_on_real_statuses(self):
        from services.filing.run import Status

        source = browser_source()
        branched = set(re.findall(r's\.status\s*===\s*"([a-z_]+)"', source))
        unknown = branched - {s.value for s in Status}
        assert not unknown, f"unreachable statuses in client.js: {sorted(unknown)}"


class TestTheGateIsOneShape:
    """The event stream, the REST schema and the client describe a stop alike.

    They did not, once: the stream sent `ask` where the read sent `kind`, and
    carried no `terminal` at all, so the review screen showed no answers to
    check and the signature screen offered a one-time-code box instead of the
    live page. Both were built by the same server and nothing compared them.

    Reading the client for a literal cannot catch that. Rename `d.kind` to
    `d.ask` where it is *read* and every text-matching check in this file
    still passes, which is why these compare the payload instead.
    """

    async def test_what_the_stream_sends_is_what_the_read_declares(self, service):
        """Every field on a gate event survives the REST schema."""
        from api.v1.schemas.runs import Gate
        from tests.conftest import drive

        run = service.create(filing_id="fixture")
        await drive(run, stop_at="review")

        sent = next(e.data for e in reversed(run.log.events) if e.kind == "gate")
        assert sent, "parked, but the stream described no gate"

        kept = Gate.model_validate(sent).model_dump()
        for name, value in sent.items():
            assert name in kept, (
                f"the stream sends {name!r} and the REST schema drops it")
            assert kept[name] == value, name

    def test_every_gate_field_the_client_reads_is_one_the_schema_has(self):
        """A `d.thing` nothing sends is undefined in the browser for ever."""
        from api.v1.schemas.runs import Gate

        declared = set(Gate.model_fields)
        # Names the client builds for itself, or reads off other event kinds.
        not_a_gate = {"url", "redacted_regions", "status", "stopped_at",
                      "confirmation", "detail", "waited_seconds", "boxes",
                      "note", "choices", "kind_of", "goal"}
        read = keys_the_client_reads("d") - not_a_gate

        # Only assert over names the schema plausibly owns: anything the
        # client reads that looks like a gate field has to be declared.
        for name in read & (declared | {"ask", "terminal", "shows_page"}):
            assert name in declared, (
                f"client.js reads d.{name} and Gate does not declare it")


class TestEveryStopCanBeAnswered:
    """A stop that shows the live page still needs a way to answer it.

    The regression this exists for: showing the page was branched on
    `shows_page`, and that branch *replaced* the answer control instead of
    sitting above it. So at a captcha the claimant was shown the page, read
    the word off it, and had nowhere to type it, and the copy told them to
    answer on the page itself, which does nothing, because the filing is
    parked on an `interrupt` and only an answer sent back resumes it.

    Only the signature is page-only, because signing happens on the page.

    This reads the source, which is weaker than running the renderer. It
    encodes the one structural fact that broke: the page-only branch is
    guarded by `terminal`, never by `shows_page`.
    """

    def test_only_a_terminal_stop_renders_the_page_on_its_own(self):
        source = CLIENT.read_text()
        assert "if (g.terminal) {" in source, (
            "the page-only branch must be guarded by `terminal`")
        assert "if (g.showsPage) {" not in source, (
            "guarding the body on `shows_page` is what removed the answer box")

    def test_the_answering_branches_include_the_page(self):
        """Both ways of answering keep the page above them."""
        source = CLIENT.read_text()
        assert source.count("body = live +") == 2, (
            "the option buttons and the input box must both sit under the "
            "live page, or a claimant cannot read what they are answering")

    def test_a_field_stop_is_not_terminal(self, service):
        """Which is what makes the two branches different in the first place."""
        run = service.create(filing_id="fixture")
        run.asked = {"ask": "field", "prompt": "?", "field": "Captcha word"}
        gate = run._asked_dict() or {}

        assert gate.get("shows_page") is True, "it is a question about the page"
        assert not gate.get("terminal"), "and it is answerable, unlike a signature"
