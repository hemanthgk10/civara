"""The request and response shapes for the live signature screen.

They are exactly what the browser may send and receive; anything else is
rejected before it can reach a filing.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Input(BaseModel):
    """POST /runs/{id}/input. One relayed interaction with the live page."""

    action: Literal["click", "type", "key", "scroll"]
    x: float | None = Field(default=None, description="page coordinates, 1:1")
    y: float | None = None
    text: str | None = Field(default=None, max_length=500)
    key: str | None = Field(default=None, max_length=40)
    dy: float | None = Field(default=None, description="scroll delta")
