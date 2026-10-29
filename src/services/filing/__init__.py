"""One filing, and the parts of its lifecycle.

    service.py      starts filings and keeps track of them. The way in.
    run.py          one filing: its state, and what a caller may read
    events.py       the running commentary, and the stream a screen reads

Stopping to ask the person something is not a module here. It is an
`interrupt()` in the agency's own graph, because which questions get asked, and
whether there are any at all, is a fact about that agency's portal rather than
about filing in general.
"""
