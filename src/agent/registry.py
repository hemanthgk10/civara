"""Which agent files with which agency.

Every entry in `filings.yaml` names its agent, and this turns that name into
the class that does the work. Adding an agency means a catalogue entry and a
file in `agents/`, and nothing in `services/` changes.

It refuses an unknown name rather than falling back to something. Guessing
here would send somebody's claim to the wrong agency because a catalogue entry
forgot to say which one it belonged to.
"""

from __future__ import annotations

from agent.agents import AGENTS
from agent.kit.journey.base import Agent

_BY_NAME: dict[str, type[Agent]] = {a.name: a for a in AGENTS}


class NoSuchAgent(LookupError):
    """The catalogue names an agent nothing implements."""


def agent_named(name: str | None) -> type[Agent]:
    """The agent class for a catalogue entry's `agent:` field.

    Raises:
        NoSuchAgent: if the entry names nothing, or names something unknown.
            Deliberately loud and deliberately not defaulted: quietly filing
            with California's journey because an entry forgot to say is how
            somebody's claim goes to the wrong agency.
    """
    if not name:
        raise NoSuchAgent(
            "this filing names no agent. Add `agent:` to its entry in "
            f"filings.yaml. Have: {sorted(_BY_NAME)}")
    try:
        return _BY_NAME[name]
    except KeyError:
        raise NoSuchAgent(
            f"no agent {name!r}. Have: {sorted(_BY_NAME)}") from None


def known() -> list[str]:
    return sorted(_BY_NAME)
