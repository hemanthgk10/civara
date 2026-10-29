"""What every agency's agent is built from. Nothing in here knows an agency.

    journey/   what a journey is made of: the base class, the steps, the veto
    browser/   a browser to drive, and screenshots of it
    record/    the citizen's details and their logins
    llm.py     every model call, scrubbed of private values

Adding an agency touches none of this. If it turns out to, that is worth
noticing: it usually means something about one agency was written here by
mistake.
"""
