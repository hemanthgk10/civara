"""What the service reports about itself.

The one worth reading twice is `civara_refusals_total`. Each of those is a
suggestion the model made that was checked against the page and the citizen's
record and found to be ungrounded, an invented value, a box nobody can see,
an attempt to act on an oath. It is a hallucination rate measured against
ground truth rather than a judge's opinion of one.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import pytest

import metrics
from agent.kit.journey import safety


class TestEveryRefusalHasAName:
    """The mapping from a refusal to a metric label is a string match.

    That is fragile on purpose rather than by accident: `safety` stays a plain
    answer to "may we act?" with no notion of being measured, and this is the
    test that fails if one of its messages is reworded and the metric would
    quietly become `other`.
    """

    #: Every message `safety.refuse` can return. Kept here so a new refusal
    #: without a label fails this test rather than going uncounted.
    MESSAGES: ClassVar[list[str]] = [
        "not something a person could see on this page",
        "would swear to something, and only the claimant may do that",
        "this page swears to something, so only the claimant may act on it",
        "would type something nobody gave us: ['N/A']. Only the claimant "
        "can answer that",
    ]

    @pytest.mark.parametrize("message", MESSAGES)
    def test_it_lands_on_a_real_label(self, message):
        assert any(phrase in message for phrase in metrics.REASON_CODES), \
            f"no metric label for: {message!r}"

    def test_every_check_in_safety_is_represented(self):
        """Every refusal `refuse` can give is matched by a label.

        Read from the syntax tree, not by matching the text of a `return`
        line: doing it by text missed the refusal written across two lines as
        `return (f"..."`, so the guard saw three checks where there were four.

        And it compares the *mapping*, not the counts. Counting was the
        original idea, three checks, three labels, and it was already the
        wrong invariant: the two attestation refusals are different sentences
        that share one reason, quite correctly, so equal counts would forbid a
        thing there is nothing wrong with. What matters is that no refusal
        falls through to "other".
        """
        import ast

        tree = ast.parse(Path(safety.__file__).read_text())
        body = next(n for n in ast.walk(tree)
                    if isinstance(n, ast.AsyncFunctionDef) and n.name == "refuse")
        refusals = [n.value for n in ast.walk(body)
                    if isinstance(n, ast.Return) and n.value is not None
                    and not (isinstance(n.value, ast.Constant)
                             and n.value.value is None)]
        assert refusals, "no refusals found, has refuse() been renamed?"
        for refusal in refusals:
            words = " ".join(
                part.value for part in ast.walk(refusal)
                if isinstance(part, ast.Constant) and isinstance(part.value, str))
            assert any(phrase in words for phrase in metrics.REASON_CODES), words

    def test_an_unrecognised_reason_is_still_counted(self):
        before = _reading("civara_refusals_total", reason="other")
        metrics.refusal("something nobody thought of")
        assert _reading("civara_refusals_total", reason="other") == before + 1


class TestTheEndpoint:
    def test_it_serves_prometheus_text(self):
        body, content_type = metrics.latest()
        assert b"civara_filings_total" in body
        assert "text/plain" in content_type

    def test_it_is_outside_the_versioned_api(self):
        """A monitoring system should not have to follow our versioning."""
        from api.app import app

        paths = {r.path for r in app.routes if hasattr(r, "path")}
        assert "/metrics" in paths
        assert "/api/v1/metrics" not in paths


def _reading(name: str, **labels) -> float:
    """One counter's current value. `prometheus_client` appends `_total`."""
    from prometheus_client import REGISTRY

    value = REGISTRY.get_sample_value(name, labels)
    return value if value is not None else 0.0
