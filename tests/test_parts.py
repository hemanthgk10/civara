"""The pieces of a filing that need no browser.

This file is the point of the split. Everything here runs without Chromium, a
portal or a network, so it finishes in milliseconds, where the same behaviour
tested through `FilingRun` costs a browser launch and a walk through a
four-page wizard.

Before the split these were 639 lines of one class, and the only way to assert
that a gate remembers a decision was to drive a whole filing to reach it.
"""

from __future__ import annotations

import asyncio

import pytest

from services.filing.events import Event, EventLog, Kind


class TestEventLog:
    def test_events_are_numbered_from_zero(self):
        log = EventLog()
        log.emit(Kind.start, "one")
        log.emit(Kind.step, "two")
        assert [e.seq for e in log.events] == [0, 1]
        assert len(log) == 2

    def test_an_unknown_kind_is_refused(self):
        """A bad kind fails here, not as a UI that quietly ignores an event."""
        with pytest.raises(ValueError):
            EventLog().emit("gossip", "not a kind")     # type: ignore[arg-type]

    def test_listeners_are_called_as_it_happens(self):
        log = EventLog()
        seen: list[Event] = []
        log.listen(seen.append)
        log.emit(Kind.note, "now")
        assert [e.message for e in seen] == ["now"]

    def test_a_listener_sees_events_in_order(self):
        log = EventLog()
        seen: list[str] = []
        log.listen(lambda e: seen.append(e.message))
        for word in ("a", "b", "c"):
            log.emit(Kind.note, word)
        assert seen == ["a", "b", "c"]

    async def test_the_stream_replays_then_ends_when_closed(self):
        log = EventLog()
        log.emit(Kind.start, "one")
        log.emit(Kind.done, "two")
        log.close()

        async with asyncio.timeout(5):
            got = [e.message async for e in log.stream()]
        assert got == ["one", "two"]

    async def test_the_stream_resumes_from_a_sequence_number(self):
        log = EventLog()
        for word in ("a", "b", "c", "d"):
            log.emit(Kind.note, word)
        log.close()

        async with asyncio.timeout(5):
            got = [e.seq async for e in log.stream(after=1)]
        assert got == [2, 3]

    async def test_the_stream_carries_live_events_then_ends(self):
        log = EventLog()
        received: list[str] = []

        async def reader():
            async for event in log.stream():
                received.append(event.message)

        task = asyncio.create_task(reader())
        await asyncio.sleep(0.05)
        log.emit(Kind.note, "live")
        await asyncio.sleep(0.05)
        log.close()
        async with asyncio.timeout(5):
            await task
        assert received == ["live"]

    def test_closing_twice_is_harmless(self):
        log = EventLog()
        log.close()
        log.close()
        assert log.closed
