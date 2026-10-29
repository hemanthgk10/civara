"""The log lines are a shape a collector already understands, and carry no PII.

Two different jobs here. The shape tests are cheap and pin the key names, which
are zap's and not ours to improve: a collector reads them without being taught,
and renaming one quietly turns every line into unparsed text.

The leak test is the one that matters. Every value in the claimant's record is
something that must not be written down, and a log line is the easiest place in
the project to write one down by accident. It drives a whole filing and then
reads back every line that was logged, which is the same assertion
`test_api.py` makes about the event stream.
"""

from __future__ import annotations

import io
import json
import logging

import pytest

import logs


@pytest.fixture
def lines():
    """Capture what would have gone to stdout, parsed."""
    buffer = io.StringIO()
    logs.setup(force=True)
    logging.getLogger().handlers[0].stream = buffer

    def read() -> list[dict]:
        return [json.loads(raw)
                for raw in buffer.getvalue().strip().splitlines() if raw]

    yield read
    logging.getLogger().handlers.clear()


class TestTheShapeIsZapsShape:
    def test_a_line_carries_the_keys_a_collector_looks_for(self, lines):
        logs.get("services.filing.run").info("filing started")
        line, = lines()

        assert line["level"] == "info", "lowercase, as zap writes it"
        assert line["msg"] == "filing started", "`msg`, never `message`"
        assert line["logger"] == "services.filing.run"
        assert line["service"] == "civara"
        source, _, where = line["caller"].partition(":")
        assert source.endswith(".py") and where.isdigit(), line["caller"]
        assert line["ts"].endswith("Z"), "UTC, and readable as a time"

    def test_every_line_is_one_parseable_object(self, lines):
        """A line a collector cannot parse is worse than no line at all."""
        log = logs.get("x")
        log.info("one")
        log.warning("two")
        assert len(lines()) == 2

    def test_what_a_caller_passes_sits_flat_beside_the_rest(self, lines):
        """Zap has no nesting, so neither do we."""
        logs.get("x").info("page reached", extra={"kind": "form", "fields": 6})
        line, = lines()
        assert line["kind"] == "form" and line["fields"] == 6

    def test_an_error_carries_a_real_stack(self, lines):
        """The whole point. A filing used to fail with the traceback thrown
        away, so every cause looked the same from outside."""
        try:
            raise RuntimeError("portal said no")
        except RuntimeError:
            logs.get("x").exception("filing stopped")

        line, = lines()
        assert line["level"] == "error"
        assert "RuntimeError: portal said no" in line["stacktrace"]
        assert "test_logs.py" in line["stacktrace"], "with our frames in it"

    def test_an_unprintable_value_does_not_take_the_process_down(self, lines):
        """A log line must never be the reason a claim stops."""
        class Awkward:
            def __repr__(self): return "<awkward>"

        logs.get("x").info("odd", extra={"thing": Awkward()})
        assert lines()[0]["thing"] == "<awkward>"


class TestWhichFilingALineBelongsTo:
    def test_a_line_inside_a_filing_names_it(self, lines):
        with logs.filing("4eb9e2a4"):
            logs.get("x").info("signed in")
        assert lines()[0]["run_id"] == "4eb9e2a4"

    def test_a_line_outside_one_does_not_invent_a_run(self, lines):
        logs.get("x").info("civara up")
        assert "run_id" not in lines()[0]

    async def test_the_run_id_follows_the_work_into_a_task(self, lines):
        """The reason this is a context variable rather than an argument.

        A filing spawns the signature watch and the give-up timer as separate
        tasks. Neither is told which filing it belongs to, and both have to say
        so anyway, or their lines are the ones you cannot tie to anything when
        a claim goes wrong.
        """
        import asyncio

        async def somewhere_else():
            logs.get("x").info("still watching")

        with logs.filing("4eb9e2a4"):
            await asyncio.create_task(somewhere_else())

        assert lines()[0]["run_id"] == "4eb9e2a4"

    def test_one_filing_does_not_bleed_into_the_next(self, lines):
        with logs.filing("aaaa"):
            logs.get("x").info("first")
        with logs.filing("bbbb"):
            logs.get("x").info("second")
        logs.get("x").info("neither")

        first, second, third = lines()
        assert first["run_id"] == "aaaa"
        assert second["run_id"] == "bbbb"
        assert "run_id" not in third


class TestNothingOfTheirsIsWrittenDown:
    """The assertion this whole file exists for.

    A log line is the easiest place in the project to write down something that
    must never be written down. This drives a real filing to the signature and
    then reads back every line that was logged, the same way `test_api.py`
    reads back the event stream.
    """

    async def test_a_whole_filing_logs_nothing_private(self, service, lines):
        from tests.conftest import drive

        run = service.create(filing_id="fixture")
        await drive(run)
        written = "\n".join(json.dumps(line) for line in lines())

        assert written, "the filing logged nothing at all, so this proves nothing"
        for value, what in [
            ("123-45-6789", "their SSN"),
            ("Passw0rd!", "the portal password"),
            ("04/17/1981", "their date of birth, as a form prints it"),
            ("1981-04-17", "their date of birth, as we hold it"),
            ("2210 Alum Rock Avenue", "their street"),
            ("95116", "their ZIP"),
        ]:
            assert value not in written, f"{what} reached the logs"

    async def test_a_failed_filing_logs_a_stack_and_still_no_values(
            self, service, lines, monkeypatch):
        """The failure path is where detail is most tempting and most dangerous."""
        from agent.kit.journey import steps as steps_module
        from tests.conftest import drive

        async def explode(self, *a, **k):
            raise RuntimeError("portal fell over holding 123-45-6789")

        monkeypatch.setattr(steps_module.Steps, "sign_in", explode)
        run = service.create(filing_id="fixture")
        await drive(run)

        written = "\n".join(json.dumps(line) for line in lines())
        assert "stacktrace" in written, "a failure has to leave a stack"
        assert "RuntimeError" in written
        # The exception text itself carried the SSN. Redaction has to reach
        # the message as well as the fields around it.
        assert "123-45-6789" not in written, "the SSN came out inside the error"

    async def test_every_line_of_a_real_filing_names_the_run(
            self, service, lines):
        """Correlation is the only way to read these once two filings overlap."""
        from tests.conftest import drive

        run = service.create(filing_id="fixture")
        await drive(run)

        ours = [line for line in lines()
                if line["logger"].startswith(("services.", "agent."))]
        assert ours, "nothing was logged from inside the filing"
        assert all(line.get("run_id") == run.id[:8] for line in ours), \
            [line for line in ours if line.get("run_id") != run.id[:8]]
