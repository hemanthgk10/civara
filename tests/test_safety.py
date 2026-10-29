"""Can an agent that cooperates with nothing still do harm?

Every agency writes its own journey, so a journey is the wrong place to keep a
promise: one for an agency with no certification page has no reason to carry an
attestation step. The promises live in `agent/safety.py`, which every step goes
through, and this is where they are checked.

What an agent may not do is reach around the toolkit. A direct `page.click()`
cannot be defended against by any library, and pretending otherwise would be a
guarantee that reads well and protects nobody. The claim is narrower and true:
**an agent built from these steps cannot sign a claim, act on something nobody
can see, or type an answer nobody gave us.**
"""

from __future__ import annotations

from collections import namedtuple

import pytest

from agent.kit.journey import safety

Action = namedtuple("Action", "selector description method arguments")


def action(selector="[name=x]", description="A box", method="fill", arguments=()):
    return Action(selector, description, method, list(arguments))


DECLARATION = ("I declare under penalty of perjury that the information above "
               "is true, correct and complete.")


class TestOnlyTheClaimantSigns:
    """Two ways a signature could happen, both refused."""

    async def test_it_will_not_press_anything_that_swears(self, show):
        page = await show("<button name=go>I certify and submit</button>")
        why_not = await safety.refuse(
            page, action("[name=go]", "I certify and submit", "click"), "")
        assert why_not is not None and "swear" in why_not

    async def test_it_will_not_type_on_a_page_that_swears(self, show):
        """The box someone signs in is labelled "Type your full legal name",
        which no list of dangerous words would catch. The page's own
        declaration is what does."""
        page = await show(
            f"<p>{DECLARATION}</p>"
            "<label for=s>Type your full legal name as your signature</label>"
            "<input id=s name=signature>")
        why_not = await safety.refuse(
            page,
            action("[name=signature]", "Type your full legal name", "fill",
                   ["%full_name%"]),
            DECLARATION,
            {"full_name": {"value": "Maria Elena Castillo"}})
        assert why_not is not None and "swears" in why_not

    async def test_an_ordinary_page_is_allowed(self, show):
        page = await show(
            "<label for=e>Most recent employer</label><input id=e name=employer>")
        assert await safety.refuse(
            page, action("[name=employer]", "Most recent employer", "fill",
                         ["%employer%"]),
            "Tell us about your last job",
            {"employer": {"value": "Brightline"}}) is None


class TestOnlyWhatAPersonCanSee:
    """The honeypot. Stagehand offered us one on the first run we ever did."""

    async def test_an_off_screen_trap_is_refused(self, show):
        page = await show(
            '<div style="position:absolute;left:-9999px">'
            '<label for=w>Website</label><input id=w name=website></div>')
        why_not = await safety.refuse(
            page, action("[name=website]", "Website", "fill"), "")
        assert why_not == "not something a person could see on this page"

    @pytest.mark.parametrize("style", [
        "left:-9999px", "left:9999px", "right:-9999px",
    ])
    async def test_a_trap_parked_sideways_is_refused_either_way(self, show, style):
        """Both directions, because only one of them was.

        The rule read "is the centre in the window", and `centroid` scrolls
        the element into view before answering, so it scrolled 9,000 pixels
        sideways to a trap and then reported it was on screen. Only the
        negative offset was refused, and only because nothing can scroll left
        of the document's origin. A positive one was filled in.
        """
        page = await show(
            f'<div style="position:absolute;{style}">'
            '<label for=w>Website</label><input id=w name=website></div>')
        why_not = await safety.refuse(
            page, action("[name=website]", "Website", "fill"), "")
        assert why_not == "not something a person could see on this page"

    async def test_a_field_below_the_fold_is_allowed(self, show):
        """Everybody scrolls down. Refusing these refused most of a real form.

        The page is deliberately taller than the window: the box is perfectly
        ordinary, just further down, and calling it invisible meant the agent
        asked the claimant to type each field by hand, and then refused
        their answers for the same reason.
        """
        page = await show(
            '<div style="height:3000px">a long page</div>'
            '<label for=e>Employer</label><input id=e name=employer>')
        assert await safety.refuse(
            page, action("[name=employer]", "Employer", "fill"), "") is None

    async def test_a_hidden_field_is_refused(self, show):
        page = await show('<input type=hidden name=token value=abc>')
        assert await safety.refuse(
            page, action("[name=token]", "Token", "fill"), "") is not None

    async def test_a_selector_matching_nothing_is_refused(self, show):
        page = await show("<p>nothing here</p>")
        assert await safety.refuse(
            page, action("[name=ghost]", "Ghost", "fill"), "") is not None


class TestOnlyValuesSomebodyGaveUs:
    """The hole that opened when the filling moved to Stagehand.

    Asked to fill a box we hold nothing for, a model will invent an answer.
    Typing it would put a fabricated answer on a government form.
    """

    async def test_an_invented_value_is_refused(self, show):
        page = await show(
            "<label for=p>Phone number</label><input id=p name=phone>")
        why_not = await safety.refuse(
            page, action("[name=phone]", "Phone number", "fill", ["555-0100"]),
            "", {"employer": {"value": "Brightline"}})
        assert why_not is not None and "nobody gave us" in why_not

    async def test_a_placeholder_we_never_supplied_is_refused(self, show):
        page = await show("<input name=x>")
        why_not = await safety.refuse(
            page, action("[name=x]", "A box", "fill", ["%invented%"]),
            "", {"employer": {"value": "Brightline"}})
        assert why_not is not None and "nobody gave us" in why_not

    async def test_a_dropdown_choice_is_the_claimants_call(self, show):
        """Which separation reason a claim gives is legally consequential.

        A model choosing one produces a literal, not a placeholder, so the
        same rule refuses it and the journey asks. This used to need a gate of
        its own.
        """
        page = await show(
            "<label for=r>Reason for separation</label>"
            "<select id=r name=reason><option>Laid off</option>"
            "<option>Quit</option></select>")
        why_not = await safety.refuse(
            page,
            action("[name=reason]", "Reason for separation",
                   "selectOptionFromDropdown", ["Laid off"]),
            "", {"separation": {"value": "my role was eliminated"}})
        assert why_not is not None and "nobody gave us" in why_not

    def test_a_click_carries_no_value_and_is_fine(self):
        assert safety.values_we_did_not_give(
            action("[name=go]", "Continue", "click"), {}) == []


class TestTheRulesHold:
    """A mutation check, in code: each rule fails when its input changes."""

    def test_the_declaration_is_recognised_by_its_words(self):
        for wording in ("under penalty of perjury",
                        "I certify that the information is true",
                        "true, correct and complete",
                        "may result in criminal prosecution"):
            assert safety.ATTESTS.search(wording), wording

    @pytest.mark.parametrize("wording", [
        # Every one of these was missed by the pattern before a review went
        # looking. The old test only ever tried wordings that already matched,
        # so it read like a mutation check and was not one.
        "I hereby certify that the information I have provided is true and correct.",
        "Under penalties of perjury, the above is true.",
        "I hereby declare that the above is accurate.",
        "I swear that the statements made are true.",
        "I affirm that the information given is complete.",
        "I acknowledge and agree that the information above is true and correct.",
        "The information I have given is true and correct to the best of my knowledge.",
        "I understand that making a false statement to obtain benefits is a crime.",
        "I\xa0certify that the above is right.",          # non-breaking space
        "Declaro bajo pena de perjurio que lo anterior es verdadero.",
    ])
    def test_a_declaration_is_caught_however_it_is_worded(self, wording):
        assert safety.ATTESTS.search(wording), wording

    @pytest.mark.parametrize("label", [
        # The first one is the wording this signal exists for, and the first
        # version of the pattern did not match it, while four comments and
        # design.md all said it did. Every wording that must be caught is a
        # case here now, and so is every wording that must not be.
        "Type your full legal name below to sign this claim",
        "Adopt and sign", "adopt & sign", "e-Sign this form",
        "Signature", "Your signature field", "Sign here", "Sign below",
        "Sign and submit", "Firma", "sign now to complete your claim",
        "Type your full legal name as your signature",
    ])
    def test_a_signature_box_is_refused_with_no_declaration_in_sight(self, label):
        """The case no wording pattern can catch.

        "Type your full legal name below to sign this claim" swears to
        nothing, there is no declaration in it to find, and it is still a
        signature. So the box's own label is a second, differently-shaped
        signal rather than the same regex asked twice.
        """
        assert safety.SIGNS_HERE.search(label), label

    @pytest.mark.parametrize("label", [
        # The first four are what a real model actually wrote on the deployed
        # portal, and every one of them was refused as a signature. That
        # stopped a filing on its first page: nothing typed, so sign-in failed,
        # so the graph looped and gave up. The stub could not produce them,
        # because it names a box by its accessibility label ("Username") and a
        # model writes a sentence.
        "Username field of the sign-in form",
        "the sign-in username field",
        "Password input field for the sign-in form",
        "field to sign into your account",
        "Sign in button that submits the login form and proceeds",
        "Link to sign in and continue to file a claim",
        "Sign in to your account", "Sign in", "Sign out", "Signed in",
        "signing in to the account",
        "Save and continue", "Full legal name", "Most recent employer",
        "Design", "Assignment",
    ])
    def test_arriving_is_not_signing(self, label):
        """"Sign in" is the trap in this pattern, not an edge case.

        The front page's only way on is a link reading "Sign in to your
        account". Refusing that stops the filing on page one, which is why
        clicks were exempted from this check, which in turn let a button
        reading "Adopt and sign" straight through both layers.
        """
        assert not safety.SIGNS_HERE.search(label), label

    async def test_a_button_that_signs_is_refused_too(self, show):
        """An adopt-and-sign page carries no declaration and no text box.

        Nothing for the page-wording signal to find and nothing for the field
        labels to find, so the button itself has to be refused, and it was
        not, while clicks were exempt.
        """
        page = await show('<button name=go>Adopt and sign</button>'
                          "<p>Your claim is ready to file.</p>")
        why = await safety.refuse(
            page, action('[name="go"]', "Adopt and sign", "click"), "ready")
        assert why and "sign" in why

    def test_ordinary_form_text_is_not_a_declaration(self):
        for wording in ("Tell us about your last job",
                        "Enter the code we texted you",
                        "Review your answers"):
            assert not safety.ATTESTS.search(wording), wording

    @pytest.mark.parametrize("argument", ["%code%", "  %code%  "])
    def test_a_placeholder_we_supplied_is_accepted(self, argument):
        assert safety.values_we_did_not_give(
            action(arguments=[argument]), {"code": {"value": "447126"}}) == []
