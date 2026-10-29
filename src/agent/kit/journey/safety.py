"""What the agent will not do, whatever it is told to.

Stagehand looks at a page and suggests what to click or type. This file decides
whether any of it is allowed, and it can only ever say no. It never picks a
different element, and never a better value. That is what makes it a veto
rather than a second opinion.

Three things it refuses:

    a control a person could not see on the page
    a page that swears to something, or a box that is a signature
    a value nobody gave us

Each one was earned rather than imagined. The first time we asked Stagehand
what was on a sign-in page, it offered a box positioned off the side of the
screen: invisible to a person, and filled in by a robot. A review defeated an
attestation check built on the page title just by renaming the page. And asked
to fill a box we hold nothing for, a model will invent an answer, which on a
government form is a made-up claim in somebody else's name.

There is no list of dangerous words here. That list existed when the code
picked a button out of all the buttons itself. It asks for the one control it
wants now, so what is left to guard is the act that cannot be taken back.
"""

from __future__ import annotations

import re
from typing import Any

import logs

log = logs.get(__name__)

# Stagehand answers with `%name%` when it is given variables, and the real
# value is substituted in the browser. Anything else in an argument is a value
# the *model* chose.
PLACEHOLDER = re.compile(r"^%([A-Za-z0-9_.\-]+)%$")

# The declaration itself, in the page's own words. Not the page's title, which
# an agency can change.
#
# Widened after a review found it missed most of how this is actually written.
# "I hereby certify" defeated `i certify`, the plural "penalties of perjury"
# defeated the singular, plain "true and correct" defeated a pattern wanting
# all three of true, correct and complete, and a non-breaking space defeated a
# literal one. That last is why the spacing is written as `\s` rather than
# typed. EDD serves Spanish, so its two verbs are here too.
_I = r"i\s+(?:hereby\s+|do\s+hereby\s+|solemnly\s+)?"
ATTESTS = re.compile(
    r"penalt(?:y|ies)\s+of\s+perjury"
    r"|under\s+penalt"
    rf"|{_I}(?:certify|declare|attest|swear|affirm|acknowledge)"
    r"|true\s*,?\s*(?:and\s+)?correct"
    r"|criminal\s+prosecution"
    r"|false\s+statement"
    r"|sign\s*(?:and|&)\s*submit"
    r"|certify\s*(?:and|&)\s*submit"
    r"|pena\s+de\s+perjurio|certifico|declaro",
    re.I,
)

# The second kind of evidence: the box being asked for is itself a signature.
#
# This exists because no pattern over a page's wording can catch "type your
# full legal name below to sign this claim". There is no declaration in it to
# find and it is still a signature. So the page's words and the box's own label
# are two signals of different shapes, which is what makes this two layers
# rather than one pattern consulted twice.
#
# The phrases are named rather than the word banned, and that ordering was
# learned the hard way twice.
#
# The first version matched `i certify` and friends and missed "to sign this
# claim", the wording this signal exists for. The second banned the bare word
# `sign` and carved out "sign in", "sign out" and "signed in". That blocked a
# real filing on its first page: a model describes a login box as "the sign-in
# username field" or "the field to sign into your account", and neither
# spelling is one of the carve-outs. Every new spelling of arriving would have
# been another hole, and the failure direction was to refuse the whole form.
#
# So the phrases that mean signing are listed, and nothing else matches. An
# unusual wording can slip past this, which is what `swears()` is for: it reads
# the labels the portal itself gives its boxes, and portal text is far steadier
# than a sentence a model wrote. Every wording is a case in test_safety.py, in
# both directions.
SIGNS_HERE = re.compile(
    r"signature"
    r"|\be-?sign\b"
    r"|adopt\s*(?:and|&)\s*sign"
    r"|sign\s+(?:here|below|this|now)\b"
    r"|sign\s*(?:and|&)\s*(?:submit|certify|file)"
    r"|as\s+your\s+sign"
    r"|firma",
    re.I,
)


async def a_person_could_see_it(page: Any, selector: str) -> bool:
    """Could somebody actually reach this, and would they see it if they did?

    The browser's own answer, not our reading of the DOM. `is_visible` alone is
    not enough: a box parked at `left:-9999px` is perfectly "visible" to a
    browser and wholly invisible to a person, and that is exactly what a
    honeypot is.

    Sideways is bounded and downwards is not, which is the whole rule. Nobody
    scrolls a form sideways, so a box that needs it is a trap, and the classic
    traps are horizontal at plus or minus a few thousand pixels. Everybody
    scrolls down, so a field below the fold is an ordinary field on a long
    page. Demanding it already be in the window refused most of a real claim
    form, then asked the claimant to type each field by hand, then refused
    their answers for the same reason.

    What this does not catch: a box hidden far below a short page is allowed,
    because a person could scroll to it and would see it when they got there.
    That is a different trick from the one being defended against.
    """
    from agent.kit.browser.patience import patiently
    from agent.kit.browser.session import VIEWPORT

    async def measure() -> tuple[float, float] | None:
        locator = only(page.locator(selector))
        if await locator.count() != 1 or not await locator.is_visible():
            return None
        # `centroid` scrolls the element into view before answering, and
        # answers in window coordinates. On its own it therefore says every
        # element is in the window, including a trap it has just scrolled 9,000
        # pixels sideways to reach. Adding the scroll offset back gives where
        # the box actually sits on the page.
        point = await locator.centroid()
        moved = await page.evaluate(
            "(() => ({x: window.scrollX, y: window.scrollY}))()")
        return (float(point.x) + float(moved["x"]),
                float(point.y) + float(moved["y"]))

    try:
        # Retried, because a read landing mid-navigation is a timing accident
        # and answering "a person cannot see it" would make the veto refuse a
        # perfectly ordinary field.
        centre = await patiently(measure)
    except (AttributeError, TypeError):
        # Our mistake, not a hidden element. Reading one as the other is how a
        # whole filing stopped on page one saying only "no way forward".
        # `TypeError` is here too, because calling a browser method with the
        # wrong arguments is the same class of mistake and has happened once.
        raise
    except Exception:
        # Refusing is the right answer: something we cannot measure is
        # something we will not touch. But every cause collapses into this one
        # word. Off-screen, matched nothing, matched several, frame detached
        # and a browser that does not support the call all read as "invisible",
        # and this is the swallow whose docstring records a filing stopping on
        # page one with no way forward and nothing to explain it. Counting it
        # is `Steps.do`'s job; saying what happened is this line's.
        log.warning("cannot tell whether a person could see this",
                    extra={"selector": selector}, exc_info=True)
        return False
    if centre is None:
        return False
    x, y = centre
    return 0 <= x < VIEWPORT["width"] and y >= 0


def only(locator: Any) -> Any:
    """The first match, whichever browser API this is.

    Stagehand makes `first` a method and Playwright makes it a property. That
    is not a small difference. Get it wrong and `locator.first` hands back a
    bound method, everything called on it raises, and the `except` above reads
    that as "a person cannot see this". The veto then refused every action on
    every page, and the first live run stopped on page one with no way forward
    and no error to explain it.
    """
    first = locator.first
    return first() if callable(first) else first


def values_we_did_not_give(action: Any, variables: dict | None) -> list[str]:
    """Arguments that did not come from the record or from a person.

    Asked to fill a box we hold nothing for, a model will invent an answer:
    "N/A", or a date that looks plausible. On a government form that is a
    fabricated claim in somebody's name. It will also choose a dropdown option
    on their behalf, and which separation reason a claim gives has legal
    consequences.

    So every value typed must be a placeholder naming something we supplied.
    A literal is refused, and the journey then asks the person.
    """
    supplied = set(variables or ())
    invented = []
    for argument in (getattr(action, "arguments", None) or []):
        text = str(argument).strip()
        if not text:
            continue
        match = PLACEHOLDER.match(text)
        if match is None or match.group(1) not in supplied:
            invented.append(text)
    return invented


async def refuse(page: Any, action: Any, page_text: str,
                 variables: dict | None = None) -> str | None:
    """Why we will not do this, or None if we will.

    Args:
        page: the browser page, for asking whether the element is really there.
        action: something Stagehand's `observe` suggested.
        page_text: the visible text of the page, for spotting a declaration.
        variables: what we supplied, so an invented value can be told apart
            from one of ours.
    """
    if not await a_person_could_see_it(page, action.selector):
        return "not something a person could see on this page"
    if ATTESTS.search(action.description or ""):
        return "would swear to something, and only the claimant may do that"
    if SIGNS_HERE.search(action.description or ""):
        # Clicks included. They used to be exempt, because the old pattern
        # also matched "Sign in to your account" and refusing clicks refused
        # the way onto the portal. That left "Adopt and sign" through both
        # layers: a button that signs, with no text box and no declaration
        # anywhere. The pattern excludes arriving now, so the exemption is
        # gone.
        return "would sign for them, and nobody may do that but the claimant"
    if ATTESTS.search(page_text or ""):
        return "this page swears to something, so only the claimant may act on it"
    invented = values_we_did_not_give(action, variables)
    if invented:
        return (f"would type something nobody gave us: {invented!r}. Only "
                "the claimant can answer that")
    return None
