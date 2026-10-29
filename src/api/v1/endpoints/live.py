"""The endpoints behind the live signature screen.

They stream what the filing is doing, hand back pictures of the real agency
page, and relay the person's clicks into the session the agent signed in with.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from sse_starlette.sse import EventSourceResponse

import logs
from api.deps import get_run
from api.v1.schemas.common import ErrorResponse
from api.v1.schemas.live import Input
from services.filing.run import FilingRun

log = logs.get(__name__)

router = APIRouter()


@router.get("/{run_id}/events", summary="Watch a filing happen")
async def run_events(
    request: Request,
    run: FilingRun = Depends(get_run),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    after: int = -1,
) -> EventSourceResponse:
    """Server-sent events, replayed from the beginning by default."""
    if last_event_id is not None:
        try:
            after = int(last_event_id)
        except ValueError:
            after = -1

    async def publish():
        async for event in run.log.stream(after=after):
            if await request.is_disconnected():
                break
            yield {"id": str(event.seq), "event": event.kind,
                   "data": json.dumps(event.as_dict())}

    return EventSourceResponse(publish())


@router.get("/{run_id}/screen", summary="See the live page",
            response_class=Response,
            responses={404: {"model": ErrorResponse},
                       409: {"model": ErrorResponse},
                       200: {"content": {"image/jpeg": {}},
                             "description": "a frame of the live page"}})
async def run_screen(run: FilingRun = Depends(get_run)) -> Response:
    """A frame of the page the agent is holding open for their signature."""
    try:
        frame = await run.view.screen()
    except RuntimeError as exc:
        raise HTTPException(409, detail={"error": "nothing_to_show",
                                        "message": str(exc),
                                        "status": str(run.status)}) from exc
    return Response(content=frame, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


@router.post("/{run_id}/input", status_code=202,
             responses={404: {"model": ErrorResponse},
                        409: {"model": ErrorResponse},
                        422: {"model": ErrorResponse}},
             summary="Relay their click or keystroke to the live page")
async def run_input(body: Input, run: FilingRun = Depends(get_run)) -> dict:
    """Pass one interaction through, unmodified."""
    fields = body.model_dump(exclude_none=True)
    fields.pop("action", None)
    try:
        await run.view.act(body.action, **fields)
    except RuntimeError as exc:
        raise HTTPException(409, detail={"error": "not_accepting_input",
                                        "message": str(exc),
                                        "status": str(run.status)}) from exc
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, detail={"error": "bad_input",
                                        "message": str(exc)}) from exc
    return {"id": run.id}
