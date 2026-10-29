"""What every filing agent is, and the one thing it has to provide.

An agent is a graph of steps. `build()` returns it, and each agency writes its
own, so one agency's journey imposes nothing on another's.

That works because the promises live in the steps rather than in the graph.
See `steps.py` and `safety.py`. Write the worst graph you can and the claim
still cannot be signed by anyone but the claimant.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar, TypedDict

from agent.kit.journey.steps import Steps


class Filing(TypedDict, total=False):
    """What the graph carries, and what a restart restores.

    Small on purpose: it has to be storable. The browser is not in here and
    cannot be. A saved filing brings back every answer, never a live login.
    """

    stopped_at: str | None
    pages: int
    stored: dict
    signed: bool
    verdict: str
    signed_in: bool
    kind: str
    # How many boxes are still waiting on the claimant. Counted rather than
    # re-read so the graph can decide whether to ask again without another
    # trip to the page.
    left_to_ask: int


class Agent(ABC):
    """One agency's journey."""

    #: What `filings.yaml` puts in its `agent:` field.
    name: ClassVar[str]

    def __init__(self, *, steps: Steps) -> None:
        self.steps = steps
        self._graph: Any = None

    @abstractmethod
    def build(self) -> Any:
        """Return this agency's graph, unbuilt, using whichever steps it needs.

        Uncompiled on purpose: whether a filing is saved to disk is the run's
        business, not the journey's.
        """

    def compiled(self, checkpointer: Any = None) -> Any:
        """The graph, ready to run, saving its progress if given somewhere to."""
        return self.build().compile(checkpointer=checkpointer)

    def diagram(self) -> str:
        """This agency's journey as a picture. The reason it is a graph."""
        return str(self.compiled().get_graph().draw_mermaid())
