"""Collects the version 1 endpoints into one route table.

`api.app` mounts it at `/api/v1`, so a new resource is a module in
`endpoints/` and one line here.
"""

from __future__ import annotations

from fastapi import APIRouter

from api.v1.endpoints import live, runs

router = APIRouter()

router.include_router(runs.router, prefix="/runs", tags=["Filings"])
# Tagged separately so `/docs` groups the signature surface on its own. It is
# not CRUD, and a reader should not have to pick it out of a list.
router.include_router(live.router, prefix="/runs", tags=["Live signature"])
