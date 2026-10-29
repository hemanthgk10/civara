"""The running commentary a filing produces, and the stream a screen reads it from.

Events are numbered and kept. A browser that reloads halfway through can replay
from the beginning rather than missing everything it was not there for.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from enum import StrEnum


class Kind(StrEnum):
    """Every kind of event a filing emits."""

    start = "start"          # a filing began
    step = "step"            # a page was reached
    fill = "fill"            # a value was typed or selected
    note = "note"            # something worth saying, of no other kind
    gate = "gate"            # stopped; the citizen must act
    answered = "answered"    # they answered a gate
    readback = "readback"    # what the portal says it stored
    watching = "watching"    # holding the session, waiting for their signature
    submitted = "submitted"  # filed, with a confirmation if the agency gave one
    expired = "expired"      # we stopped waiting for their signature
    error = "error"          # we stopped rather than guess
    done = "done"            # the run ended, however it ended


@dataclass(frozen=True)
class Event:
    """Something worth showing a person."""

    seq: int
    kind: Kind
    message: str
    data: dict = field(default_factory=dict)
    at: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        return {"seq": self.seq, "kind": self.kind, "message": self.message,
                "data": self.data, "at": self.at}


class EventLog:
    """An append-only, numbered record of a filing, and its subscribers."""

    def __init__(self) -> None:
        self.events: list[Event] = []
        self._listeners: list[Callable[[Event], None]] = []
        self._queues: set[asyncio.Queue] = set()
        self._closed = False

    def __len__(self) -> int:
        return len(self.events)

    def emit(self, kind: Kind, message: str, data: dict | None = None) -> Event:
        """Record an event and hand it to everyone listening.

        After the log is closed there is nobody left to hand it to: `stream`
        has already ended for every reader, so an event appended here would be
        counted in `events` and delivered to no one, a filing reporting more
        events than any screen ever saw. So a late one is recorded and returned
        for the caller's sake, and nothing pretends it was sent.
        """
        # Coerced rather than trusted. An unknown kind is a bug that would
        # otherwise surface as a UI that quietly ignores an event.
        event = Event(seq=len(self.events), kind=Kind(kind), message=message,
                      data=data or {})
        self.events.append(event)
        if self._closed:
            return event
        for listen in self._listeners:
            listen(event)
        for queue in self._queues:
            queue.put_nowait(event)
        return event

    def listen(self, fn: Callable[[Event], None]) -> None:
        """Watch events synchronously, as each one happens."""
        self._listeners.append(fn)

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._queues.discard(queue)

    def close(self) -> None:
        """No further event will ever be emitted; open streams may end."""
        self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed

    async def stream(self, after: int = -1) -> AsyncIterator[Event]:
        """Every event since `after`, then live ones until the log closes."""
        queue = self.subscribe()
        try:
            for event in list(self.events):
                if event.seq > after:
                    yield event
                    after = event.seq
            while not self._closed:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=1.0)
                except TimeoutError:
                    continue                    # re-check whether we closed
                if event.seq > after:
                    yield event
                    after = event.seq
            while not queue.empty():            # drain the last few
                event = queue.get_nowait()
                if event.seq > after:
                    yield event
                    after = event.seq
        finally:
            self.unsubscribe(queue)
