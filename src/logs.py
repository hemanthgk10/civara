"""One JSON line per event, on stdout, for a log collector to pick up.

Every part of the project logs through here so the lines all come out the same
shape. A collector like Datadog's agent reads that shape without being taught
anything, which is the whole reason for picking a shape somebody else already
uses rather than inventing one.

The shape is Uber's zap, the Go logger: `level`, `ts`, `logger`, `caller`,
`msg`, `stacktrace`, and whatever else you pass sitting flat beside them.

    {"level":"error","ts":"2026-09-05T14:39:57.113Z",
     "logger":"services.filing.run","caller":"run.py:244",
     "msg":"filing stopped","run_id":"4eb9e2a4","stacktrace":"Traceback ..."}

A leaf module: it imports nothing of ours, so anything may import it without
making a circular import. `metrics.py` is arranged the same way and for the
same reason.

**Nothing of the claimant's goes in a log line.** Their record is full of
things that must not be written down: the SSN, the date of birth, the address,
the password. Log the *name* of a field and never its value, and where page
text has to be included at all, put it through the vault's `redact` first. The
tests will tell you if you get this wrong, and there is a list of what must
never be passed in `design.md`.
"""

from __future__ import annotations

import contextvars
import datetime as dt
import json
import logging
import sys
from contextlib import contextmanager
from typing import Any

SERVICE = "civara"

# Which filing a line belongs to, without passing an id through every function
# between here and the browser. A context variable follows the work into the
# tasks it spawns, so the signature watch and the give-up timer both inherit
# the run they belong to and say so, having never been told.
_RUN: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "civara_run_id", default=None)

# How to hide the claimant's own values in whatever is about to be written.
# Set alongside the run id, because it belongs to one person's record.
#
# It lives here, applied to every line on the way out, rather than at each
# call site. Doing it per call site means the whole thing rests on nobody ever
# forgetting, and the first thing that was forgotten was the traceback: the
# message is redacted, and then `log.exception` prints the same message again
# inside the stack, where nothing had looked.
_SCRUB: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "civara_scrub", default=None)

# What `logging` puts on every record whether we asked for it or not. Anything
# outside this set was passed by a caller and belongs in the line.
_BUILT_IN = frozenset(
    logging.LogRecord("", 0, "", 0, "", None, None).__dict__
) | {"message", "asctime", "taskName"}


@contextmanager
def filing(run_id: str, scrub: Any = None):
    """Mark everything logged inside this block as belonging to one filing."""
    token = _RUN.set(run_id)
    hidden = _SCRUB.set(scrub) if scrub is not None else None
    try:
        yield
    finally:
        _RUN.reset(token)
        if hidden is not None:
            _SCRUB.reset(hidden)


def _hide(text: str) -> str:
    """Put one string through the current filing's redaction, if there is one."""
    scrub = _SCRUB.get()
    if scrub is None:
        return text
    try:
        return str(scrub(text))
    except Exception:
        # A redaction that raises must not become a line that leaks. Refusing
        # to write it is the only safe answer, and the same choice `scrubbed`
        # makes when it cannot prove the masking worked.
        return "<redaction failed, line withheld>"


def bind(run_id: str, scrub: Any = None) -> None:
    """Say which filing the work in *this task* belongs to, and how to hide it.

    For code that runs as its own asyncio task, which a filing always does.
    Each task gets its own copy of the context, so what is set here marks every
    line that task logs and cannot reach any other filing. Use `filing()`
    instead where the work is inline and has to be undone after.

    Pass `scrub` a function that hides one person's values in a string, which
    in practice is their vault's `redact`.
    """
    _RUN.set(run_id)
    if scrub is not None:
        _SCRUB.set(scrub)


def run_id() -> str | None:
    """The filing being logged about, if we are inside one."""
    return _RUN.get()


class ZapFormatter(logging.Formatter):
    """Renders a record the way zap renders one.

    Key names are zap's and are not ours to improve: `msg` rather than
    `message`, `ts` rather than `timestamp`, lowercase levels. Collectors
    recognise them already, and a line nobody has to configure a parser for is
    the point of the exercise.
    """

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "level": record.levelname.lower(),
            # ISO-8601 rather than zap's epoch float. Zap offers both, and a
            # timestamp that reads as a time needs no remapping anywhere.
            "ts": dt.datetime.fromtimestamp(
                record.created, dt.UTC).isoformat(
                    timespec="milliseconds").replace("+00:00", "Z"),
            "logger": record.name,
            "caller": f"{record.filename}:{record.lineno}",
            "msg": _hide(record.getMessage()),
            "service": SERVICE,
        }

        here = _RUN.get()
        if here is not None:
            line["run_id"] = here

        # Flat, beside the rest, because zap has no notion of nesting. Anything
        # a caller passed as `extra=` lands here.
        for key, value in record.__dict__.items():
            if key not in _BUILT_IN and not key.startswith("_"):
                line[key] = _hide(value) if isinstance(value, str) else value

        if record.exc_info:
            # Redacted like everything else. A traceback repeats the exception
            # message, and a browser error quotes the page it failed on, which
            # on a review page is the claimant's name, address and SSN.
            line["stacktrace"] = _hide(self.formatException(record.exc_info))

        # `default=str` so a stray object cannot take the process down over a
        # log line. A line that reads oddly beats a filing that stops.
        return json.dumps(line, default=str)


_READY = False


def setup(level: int | str = logging.INFO, *, force: bool = False) -> None:
    """Send every log line to stdout as JSON. Safe to call more than once.

    Stdout rather than stderr, because a collector reads stdout and because
    stderr is where the browser and the model client write their own noise.

    Call this from anywhere a filing can start. It used to be done at the top
    of `api/app.py`, which meant `make live` and anything driving a
    `FilingService` directly ran with logging never configured at all.
    """
    global _READY
    if _READY and not force:
        return

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(ZapFormatter())

    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(level)

    # Third parties talk a great deal at INFO and none of it is about a claim.
    # Stagehand is quietened where it is created, in `browser/session.py`,
    # because its own switch is an argument rather than a logger.
    for noisy in ("httpx", "httpcore", "LiteLLM", "litellm", "urllib3",
                  "asyncio", "websockets", "markdown_it"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _READY = True


def get(name: str) -> logging.Logger:
    """The logger for one module. Pass `__name__`."""
    return logging.getLogger(name)
