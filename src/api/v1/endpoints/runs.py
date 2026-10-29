"""Starting a filing, reading it, and answering what it stopped for.

Transport only: each endpoint parses the request, calls the service, and turns
its errors into HTTP codes a browser can act on.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

import logs
from agent.kit.record.secrets import MissingLogin
from api.deps import get_filing_service, get_run
from api.v1.schemas.common import ErrorResponse
from api.v1.schemas.runs import AnswerGate, Run, RunRef, StartRun
from services.catalog import NothingToFile, TooManyToFile
from services.filing.run import FilingRun
from services.filing.service import FilingService

log = logs.get(__name__)

router = APIRouter()


@router.post("", response_model=RunRef, status_code=201,
             responses={404: {"model": ErrorResponse}},
             summary="Start a filing")
async def start_run(
    body: StartRun,
    service: FilingService = Depends(get_filing_service),
) -> RunRef:
    """Set a filing going and return at once. It runs for minutes, not
    milliseconds.
    """
    try:
        run = service.start(when=body.when, filing_id=body.filing_id,
                            watch_for_signature=body.watch)
    except MissingLogin as exc:
        raise HTTPException(409, detail={"error": "account_not_connected",
                                         "message": str(exc)}) from exc
    except TooManyToFile as exc:
        # Choosing which benefit somebody claims is not ours to decide.
        raise HTTPException(409, detail={"error": "they_must_choose",
                                        "message": str(exc)}) from exc
    except NothingToFile as exc:
        status = 404 if body.filing_id else 422
        code = "no_such_filing" if body.filing_id else "nothing_to_file"
        raise HTTPException(status, detail={"error": code,
                                           "message": str(exc)}) from exc
    return RunRef(id=run.id, status=str(run.status))


@router.get("", response_model=list[Run], summary="List filings")
def list_runs(service: FilingService = Depends(get_filing_service)) -> list[Run]:
    return [Run.model_validate(run.snapshot()) for run in service.list()]


@router.get("/{run_id}", response_model=Run,
            responses={404: {"model": ErrorResponse}},
            summary="Read one filing")
def read_run(run: FilingRun = Depends(get_run)) -> Run:
    return Run.model_validate(run.snapshot())


@router.post("/{run_id}/answer", status_code=202,
             responses={404: {"model": ErrorResponse},
                        409: {"model": ErrorResponse}},
             summary="Answer what the filing is waiting on")
async def answer_run(body: AnswerGate,
                     run: FilingRun = Depends(get_run)) -> dict:
    try:
        await run.answer(body.value)
    except ValueError as exc:
        # Not one of the answers offered. The filing stays parked, so this is
        # a bad request rather than a conflict. Ask again with a real option.
        raise HTTPException(422, detail={"error": "not_an_option",
                                         "message": str(exc),
                                         "status": str(run.status)}) from exc
    except RuntimeError as exc:
        # Not an error on the citizen's part. They answered something that had
        # already been answered, or the run moved on. 409, not 500.
        raise HTTPException(409, detail={"error": "not_waiting",
                                        "message": str(exc),
                                        "status": str(run.status)}) from exc
    return {"id": run.id, "status": str(run.status)}
