"""Everything that touches a browser, split by what you would change.

    agents/       one file per agency. The only place a new one goes.
    kit/          what every agency is built from. Nothing here knows an agency.
    registry.py   which file in `agents/` files with which agency

Adding New York means a file in `agents/`, a line in `agents/__init__.py`, and
an `agent:` key on its entry in `filings.yaml`. Nothing in `kit/` changes, and
nothing in `services/` or `api/` does either. If a change to `kit/` turns out
to be needed, that is worth noticing: it usually means something about one
agency got written in the wrong place.
"""
