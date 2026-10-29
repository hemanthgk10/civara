"""How an endpoint gets hold of the filing service, or one filing.

FastAPI hands these in, so the endpoints need to know nothing about where the
service was created or how runs are stored.
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request

from services.filing.run import FilingRun
from services.filing.service import FilingService


def get_filing_service(request: Request) -> FilingService:
    service = getattr(request.app.state, "filing_service", None)
    if service is None:                     # pragma: no cover - lifespan failed
        raise RuntimeError("filing service is not running")
    return service


def get_run(
    run_id: str,
    service: FilingService = Depends(get_filing_service),
) -> FilingRun:
    """Resolve the run in the path.

    Raises:
        HTTPException: 404 if this process has no run with that id. Runs are
            held in memory, so a restart loses them. See design.md.
    """
    try:
        return service.get(run_id)
    except KeyError as exc:
        raise HTTPException(
            404, detail={"error": "no_such_run", "id": run_id}) from exc
