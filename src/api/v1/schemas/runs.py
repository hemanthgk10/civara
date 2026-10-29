"""The request and response shapes for a filing.

They spell out what is allowed to cross the HTTP boundary, which is also how a
citizen's own values are kept from crossing it by accident.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class StartRun(BaseModel):
    """What a browser sends to start a filing.

    Note what is *not* in it: the agency. The browser says what happened to
    the person; the server works out who to file with from their own record.

    POST /runs"""

    when: str = Field(default="job_loss",
                      description="the life event they reported. The agency is "
                                  "worked out from this and the state on their "
                                  "own record. A caller does not choose it.")
    filing_id: str | None = Field(default=None,
                                  description="only when they have already "
                                              "picked between two options")
    watch: bool = Field(default=True,
                        description="hold the session after the signature to "
                                    "capture the confirmation number")


class AnswerGate(BaseModel):
    """One answer to whatever the filing stopped and asked for.

    POST /runs/{id}/answer"""

    value: str = Field(min_length=1, max_length=500,
                       description="their answer, exactly as they gave it")


class Gate(BaseModel):
    """Whatever the filing has stopped for."""

    kind: str
    prompt: str
    options: list[str] = []
    field: str | None = None
    #: Set on the signature, which is the one stop nobody answers. The
    #: screen shows the live page for it rather than an input. Without it
    #: here, `GET /runs/{id}` described that gate differently from the event
    #: stream, and only the stream was believed.
    terminal: bool | None = None
    #: Whether the agency's own page is on offer for this stop. True for the
    #: signature and for any box we could not fill. An are-you-human word is
    #: printed on the page, and asking somebody to read it back without
    #: showing it to them is a guessing game.
    shows_page: bool = False
    heading: str | None = None


class Step(BaseModel):
    """One page the agent handled."""

    heading: str


class RunRef(BaseModel):
    """What POST /runs returns: the id to watch, and nothing else yet."""

    id: str
    status: str


class Run(BaseModel):
    """Everything a caller may read about one filing.

    GET /runs/{id}"""

    id: str
    status: str
    portal: str | None = None
    target: str | None = None
    pages_filled: int = 0
    steps: list[Step] = []
    gate: Gate | None = None
    readback: dict[str, str] = Field(
        default={}, description="what the portal says it stored, masked")
    confirmation: str | None = None
    submitted_at: float | None = None
    stopped_at: str | None = None
    error: str | None = None
    started_at: float | None = None
    finished_at: float | None = None
    events: int = 0
