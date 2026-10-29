"""The HTTP surface. Thin by design: these assert transport, not filing.

Every route is exercised through a real ASGI request. What is *not* asserted
here is what the filing does: that belongs in test_gates.py, and duplicating it
across the boundary would only make both suites slower to change.
"""

from __future__ import annotations

import asyncio
import json

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from agent.agents.edd_ca import REVIEW_OK
from api.app import app
from api.deps import get_filing_service


@pytest_asyncio.fixture
async def client(service):
    app.dependency_overrides[get_filing_service] = lambda: service
    async with AsyncClient(transport=ASGITransport(app=app),
                           base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def pump(run, until: str | None = None) -> None:
    """Answer whatever the filing stops for, until `until` is what waits.

    It used to poll `run.gates.waiting` and answer through a gate keeper. A
    filing now *returns* when it needs somebody and is started again with
    their answer, so there is nothing to poll: `drive` in conftest runs it and
    stops where asked.
    """
    from tests.conftest import drive

    await drive(run, stop_at=until)


async def drive_to_signature(run) -> None:
    """Answer until the live page is on offer.

    The signature is never answered, because nobody sends it back, so `drive` stops
    there of its own accord, and `available()` is the condition that actually
    means "they can sign now".
    """
    await pump(run, until="signature")
    async with asyncio.timeout(30):
        while not run.view.available():
            assert not run.finished, "the run ended before the signature"
            await asyncio.sleep(0.05)


async def finish(run) -> None:
    """Drive a filing to an actual end, so its event stream closes.

    A filing resting at the signature has not finished, and reading its whole
    stream would wait for ever, correctly, since more events may come. Saying
    something looks wrong is a real end, and nothing is submitted.
    """
    from agent.agents.edd_ca import REVIEW_WRONG
    from tests.conftest import drive

    await drive(run, {"review": REVIEW_WRONG})


async def start(client, filing: str = "fixture", watch: bool = False) -> str:
    """Start a filing by id.

    By id rather than by life event, because the fixture catalogue deliberately
    lives in a made-up state, so a test can never resolve to the real portal
    by accident. `watch` is off by default: holding the browser open for the
    session TTL only matters to the tests that need the live page.
    """
    response = await client.post("/api/v1/runs",
                                 json={"filing_id": filing, "watch": watch})
    assert response.status_code == 201
    return response.json()["id"]


class TestStarting:
    async def test_a_filing_starts_and_returns_at_once(self, client, service):
        response = await client.post("/api/v1/runs", json={"filing_id": "fixture"})
        assert response.status_code == 201
        body = response.json()
        assert body["id"] and body["status"] in ("pending", "running")
        # It deliberately does not wait for the filing, so it stops it: a
        # browser closed under a running one hangs the fixture teardown.
        for run in service.list():
            if run._task is not None:
                run._task.cancel()

    async def test_an_unknown_target_is_a_404(self, client):
        response = await client.post("/api/v1/runs", json={"filing_id": "atlantis"})
        assert response.status_code == 404
        assert response.json()["detail"]["error"] == "no_such_filing"

    async def test_an_unknown_run_is_a_404(self, client):
        response = await client.get("/api/v1/runs/nope")
        assert response.status_code == 404
        assert response.json()["detail"]["error"] == "no_such_run"

    async def test_runs_are_listed(self, client, service):
        await start(client)
        await start(client)
        response = await client.get("/api/v1/runs")
        assert response.status_code == 200
        assert len(response.json()) == 2
        for run in service.list():
            await pump(run)


class TestAnswering:
    async def test_their_answer_over_http_resumes_the_filing(
            self, client, service):
        run_id = await start(client)
        run = service.get(run_id)
        await pump(run, until="field")

        response = await client.post(f"/api/v1/runs/{run_id}/answer",
                                     json={"value": "Laid off (lack of work)"})
        assert response.status_code == 202

        await pump(run, until="review")
        response = await client.post(f"/api/v1/runs/{run_id}/answer",
                                     json={"value": REVIEW_OK})
        assert response.status_code == 202

        await pump(run)
        body = (await client.get(f"/api/v1/runs/{run_id}")).json()
        assert body["stopped_at"] == "signature"
        assert body["gate"]["kind"] == "signature"

    async def test_answering_when_nothing_waits_is_a_409(
            self, client, service):
        run_id = await start(client)
        response = await client.post(f"/api/v1/runs/{run_id}/answer",
                                     json={"value": "hello"})
        assert response.status_code == 409
        assert response.json()["detail"]["error"] == "not_waiting"
        await pump(service.get(run_id))

    async def test_an_empty_answer_never_reaches_the_run(
            self, client, service):
        run_id = await start(client)
        response = await client.post(f"/api/v1/runs/{run_id}/answer",
                                     json={"value": ""})
        assert response.status_code == 422
        await pump(service.get(run_id))


class TestSignatureSurface:
    async def test_the_live_page_is_refused_when_it_is_not_the_question(
            self, client, service):
        run_id = await start(client)
        run = service.get(run_id)
        # The review, where the answers are read back in our own words: there
        # is nothing on the page for them to look at, so it stays shut.
        await pump(run, until="review")

        response = await client.get(f"/api/v1/runs/{run_id}/screen")
        assert response.status_code == 409
        assert response.json()["detail"]["error"] == "nothing_to_show"

        response = await client.post(f"/api/v1/runs/{run_id}/input",
                                     json={"action": "click", "x": 5, "y": 5})
        assert response.status_code == 409
        assert response.json()["detail"]["error"] == "not_accepting_input"
        await pump(run)

    async def test_at_the_signature_it_serves_a_frame_and_takes_input(
            self, client, service):
        run_id = await start(client, filing="fixture_slow", watch=True)
        run = service.get(run_id)
        await drive_to_signature(run)

        response = await client.get(f"/api/v1/runs/{run_id}/screen")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/jpeg"
        assert response.content[:3] == b"\xff\xd8\xff"

        response = await client.post(f"/api/v1/runs/{run_id}/input",
                                     json={"action": "scroll", "dy": 40})
        assert response.status_code == 202
        await pump(run)

    async def test_an_unknown_action_is_a_422(self, client, service):
        run_id = await start(client, filing="fixture_slow", watch=True)
        run = service.get(run_id)
        await drive_to_signature(run)

        response = await client.post(f"/api/v1/runs/{run_id}/input",
                                     json={"action": "teleport"})
        assert response.status_code == 422        # rejected by the schema
        await pump(run)


class TestEvents:
    async def test_the_stream_replays_the_whole_filing(
            self, client, service):
        run_id = await start(client)
        run = service.get(run_id)
        await finish(run)

        events = await collect(client, f"/api/v1/runs/{run_id}/events")
        assert [e["seq"] for e in events] == list(range(len(events)))
        assert events[0]["kind"] == "start"
        assert events[-1]["kind"] == "done"

    async def test_last_event_id_resumes_instead_of_replaying(
            self, client, service):
        run_id = await start(client)
        await finish(service.get(run_id))

        events = await collect(client, f"/api/v1/runs/{run_id}/events",
                               headers={"Last-Event-ID": "3"})
        assert events[0]["seq"] == 4

    async def test_no_sensitive_value_crosses_the_wire(
            self, client, service):
        run_id = await start(client)
        await finish(service.get(run_id))

        raw = await raw_stream(client, f"/api/v1/runs/{run_id}/events")
        assert "123-45-6789" not in raw            # their SSN
        assert "Passw0rd!" not in raw              # the portal password
        assert "04/17/1981" not in raw             # their DOB, as it is typed
        snapshot = (await client.get(f"/api/v1/runs/{run_id}")).text
        assert "123-45-6789" not in snapshot


async def raw_stream(client, url, headers=None) -> str:
    async with asyncio.timeout(30):
        async with client.stream("GET", url, headers=headers or {}) as response:
            assert response.status_code == 200
            return "".join([chunk async for chunk in response.aiter_text()])


async def collect(client, url, headers=None) -> list[dict]:
    text = await raw_stream(client, url, headers)
    return [json.loads(line[6:]) for line in text.splitlines()
            if line.startswith("data: ")]
