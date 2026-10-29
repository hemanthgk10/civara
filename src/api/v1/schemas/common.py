"""Shapes that more than one endpoint uses.

Kept together so two endpoints cannot quietly disagree about what an error
looks like.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    """Why a request was refused: a short code, and a line for a person."""
    error: str = Field(description="a stable code to branch on, e.g. not_waiting")
    message: str | None = Field(default=None, description="for a person to read")
    id: str | None = None
    status: str | None = Field(default=None, description="the run's status, if it has one")


class ErrorResponse(BaseModel):
    """The body of any 4xx from this API."""
    detail: ErrorDetail
