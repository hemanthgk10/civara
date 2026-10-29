"""Nothing of theirs reaches a model provider without being checked first.

The primary guarantee elsewhere is structural: `map_fields` is shown element
labels and profile *keys*, never values, so it cannot leak an SSN because it was
never given one.

This is the second line, for the cases where a model genuinely needs a page's
words, and the review page's words are their SSN, because the portal prints it
back at them. Mask, then prove the masking worked, then send. A guard that fails
must cost a feature, never a disclosure.
"""

from __future__ import annotations

import pytest

from agent.kit.llm import PIILeak, scrubbed
from agent.kit.record.secrets import Vault
from tests.conftest import ROOT

REVIEW_PAGE = """Review your claim
full_name: Maria Elena Castillo
ssn: 123-45-6789
dob: 04/17/1981
address: 2210 Alum Rock Avenue, Apt 4, San Jose, CA 95116
weekly_pay: 1340
employer: Brightline Logistics Inc.
"""


@pytest.fixture
def vault():
    return Vault.load(ROOT / "profile" / "maria.yaml")


class TestScrubbing:
    def test_their_values_do_not_survive(self, vault):
        clean = scrubbed(REVIEW_PAGE, vault)
        for value in ("123-45-6789", "04/17/1981", "2210 Alum Rock", "95116"):
            assert value not in clean

    def test_the_page_stays_readable(self, vault):
        """A model still has to be able to tell what kind of page this is."""
        clean = scrubbed(REVIEW_PAGE, vault)
        assert "Review your claim" in clean
        assert "ssn:" in clean, "the label survives; only the value goes"

    def test_what_is_not_theirs_is_left_alone(self, vault):
        """Over-masking would make the page useless to read."""
        assert "Brightline Logistics Inc." in scrubbed(REVIEW_PAGE, vault)

    def test_a_date_is_caught_in_the_form_the_portal_prints_it(self, vault):
        """Stored as 1981-04-17, printed as 04/17/1981. A masker that only knew
        the stored form would miss it coming back, which was a real defect."""
        assert "04/17/1981" not in scrubbed("dob 04/17/1981", vault)
        assert "1981-04-17" not in scrubbed("dob 1981-04-17", vault)

    def test_it_refuses_rather_than_sends_when_masking_fails(self):
        """The whole point of verifying. A masker that silently half-worked is
        worse than no masker, because nobody would look again."""
        class Half:
            """Claims a value is sensitive and then fails to mask it."""
            def mask(self, text):
                return text
            def sensitive_renderings(self):
                return ["123-45-6789"]

        with pytest.raises(PIILeak):
            scrubbed(REVIEW_PAGE, Half())

    def test_the_refusal_says_how_much_and_that_nothing_went(self):
        class Half:
            def mask(self, text):
                return text
            def sensitive_renderings(self):
                return ["123-45-6789", "04/17/1981"]

        with pytest.raises(PIILeak, match="Nothing was sent"):
            scrubbed(REVIEW_PAGE, Half())


class TestTheStagehandPathIsScrubbed:
    """Stagehand builds its own prompts, so the masking has to sit under it.

    This is where a rewrite broke it. `scrubbed()` used to be called from
    `complete()`, which `map_fields` used; when the filling moved to
    Stagehand's `act`, `complete` lost its last caller and the masking went
    with it. The callback Stagehand actually uses refused screenshots and
    nothing else, so a review page would have sent an SSN to the model.
    """

    @staticmethod
    def _page_with_an_ssn(record):
        from types import SimpleNamespace

        ssn = str(record.resolve("identity.ssn"))
        message = SimpleNamespace(role="user", content=[
            {"type": "text",
             "text": f"Review your claim. Social Security number: {ssn}"}])
        return ssn, SimpleNamespace(system_prompt="You read pages.",
                                    messages=[message])

    def test_a_sensitive_value_never_reaches_the_model(self, vault):
        from agent.kit import llm

        ssn, params = self._page_with_an_ssn(vault)
        sent = llm._to_litellm(params, vault)

        assert not any(ssn in m["content"] for m in sent)
        assert any("•" in m["content"] for m in sent), "it should be masked"

    def test_without_a_record_nothing_is_masked(self, vault):
        """Named so the risk is on the record: a session opened without a
        record scrubs nothing. `Sessions.open` is given one, and this is the
        assertion that says why it must be."""
        from agent.kit import llm

        ssn, params = self._page_with_an_ssn(vault)
        assert any(ssn in m["content"] for m in llm._to_litellm(params))

    def test_the_callback_carries_the_record_through(self):
        """`stagehand_model(record)` is what `Sessions.open` passes."""
        from agent.kit.llm import _generate, stagehand_model

        assert stagehand_model() is _generate, "no record: the bare callback"
        assert stagehand_model("a record") is not _generate, "a record: wrapped"
