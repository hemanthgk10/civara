"""What the service reports about itself, for Prometheus to read.

This file imports nothing of ours, which is what lets any part of the project
import it without creating a loop. `agent/`, `services/` and `api/` all do.

Nothing here decides anything. In particular `agent/kit/journey/safety.py` does
not import this: the veto answers whether we may act, and a safety primitive
that also knew it was being counted would be two jobs in one place. The count
happens where the refusal is handled, in `Steps.do`.
"""

from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

# --------------------------------------------------------------- the filings

FILINGS = Counter(
    "civara_filings_total",
    "Filings that reached an end, by where they came to rest.",
    ["status", "agency"],
)

FILING_SECONDS = Histogram(
    "civara_filing_seconds",
    "Wall clock from starting a filing to it coming to rest.",
    ["agency"],
    # A filing is minutes, not milliseconds, and most of it is somebody
    # reading their phone.
    buckets=(5, 15, 30, 60, 120, 300, 600, 1800),
)

PARKED_SECONDS = Histogram(
    "civara_parked_seconds",
    "How long a filing waited for a person, by what it asked for.",
    ["ask"],
    buckets=(5, 15, 30, 60, 300, 900, 3600),
)

PAGES = Counter(
    "civara_pages_total",
    "Pages an agent worked on, by what it decided the page was.",
    ["kind"],
)

# ---------------------------------------------------------------- the model

MODEL_CALLS = Counter(
    "civara_model_calls_total",
    "Calls that left for a model.",
    ["operation"],
)

MODEL_TOKENS = Counter(
    "civara_model_tokens_total",
    "Tokens billed, in and out.",
    ["direction"],
)

MODEL_SECONDS = Histogram(
    "civara_model_seconds",
    "How long a model took to answer.",
    buckets=(0.5, 1, 2, 4, 8, 16, 32),
)

# ------------------------------------------------------- what we refused to do

REFUSALS = Counter(
    "civara_refusals_total",
    "Suggestions from the model that we would not act on, by why not.",
    ["reason"],
)

#: The refusals `safety.refuse` can return, as short labels.
#:
#: A mapping rather than a code on the refusal itself, so `safety.py` stays a
#: plain answer to "may we do this?" with no notion of being measured. The
#: coupling is a string match, which is fragile, so a test asserts that every
#: message safety can produce lands on a code here, and fails if one is
#: reworded.
REASON_CODES = {
    "nobody gave us": "invented_value",
    "could see": "not_perceivable",
    "swear": "would_attest",
    "would sign": "would_sign",
}


def refusal(why_not: str) -> None:
    """Count one refusal, under a short name for the reason.

    This is the closest thing here to a measure of the model making things up,
    and it is not a judge's opinion: each of these is a suggestion checked
    against the page and the citizen's record and found to be ungrounded.
    """
    for phrase, code in REASON_CODES.items():
        if phrase in why_not:
            REFUSALS.labels(reason=code).inc()
            return
    REFUSALS.labels(reason="other").inc()


def latest() -> tuple[bytes, str]:
    """The current readings, and the content type to serve them as."""
    return generate_latest(), CONTENT_TYPE_LATEST
