"""The work itself, with nothing about how it was asked for.

    catalog.py   what a person can file, where, and whether we can yet
    filing/      one filing: its lifecycle, and what a caller may read
    live/        showing the real agency page, and watching for a signature

Nothing in here imports FastAPI. That is what lets the tests drive a whole
filing, every stop and the signature included, with no web server anywhere in
the picture.
"""
