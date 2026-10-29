"""Filing an unemployment claim with California's benefits portal.

Everything that makes a filing Californian is in this one file, and it reads
top to bottom in the order it happens: sign in, get past the code EDD texts,
fill the claim in, check it with the claimant, and hand it over for them to
sign.

Two of those steps are here rather than in the shared code because they are
facts about this portal and not about filing in general. EDD texts a one-time
code, and EDD ends with a certification page. An agency that does neither gets
an agent without those steps, and nothing shared has to change for it.
"""

from __future__ import annotations

from typing import Any, ClassVar

import logs
from agent.kit.journey.base import Agent, Filing
from agent.kit.journey.steps import ask_person

log = logs.get(__name__)

# What the review offers. This agency's wording, so it lives with the agency.
REVIEW_OK = "Yes, that's right"
REVIEW_WRONG = "Something is wrong"


class EddCalifornia(Agent):
    """California: sign in, one-time code, the claim, a check, a signature."""

    name: ClassVar[str] = "edd_ca"

    # ------------------------------------------------------------- the nodes

    async def start(self, state: Filing) -> dict:
        await self.steps.open_the_site()
        return {"pages": 0}

    async def sign_in(self, state: Filing) -> dict:
        """Sign in when a page asks, and keep going until one does.

        EDD opens on a front page with a link, not a form, so this cannot
        assume page one. It does not guess where the door is either: it tries
        to sign in, and if the page was not asking, it presses forward and
        tries the next one. The recursion limit is what stops it if no page
        ever asks.
        """
        if await self.steps.sign_in():
            await self.steps.continue_on()
            return {"signed_in": True}
        if not await self.steps.continue_on():
            return {"stopped_at": "no way forward"}
        return {}

    async def wait_for_code(self, state: Filing) -> dict:
        """EDD texts a code to the claimant's phone.

        We cannot read their phone and would not want to, so the filing stops
        here. It costs nothing while it waits and survives a restart.
        """
        code = ask_person("otp", "Enter the code EDD just texted you")
        action = await self.steps.first("the field for the one-time code")
        if action is None:
            # Their code is gone: they read it off their phone, typed it, and
            # nothing was done with it. The journey presses on and the portal
            # bounces them. Worth its own line, because from outside this looks
            # like the claimant entering the wrong code.
            log.warning("no box to put the one-time code in, so it was lost")
        if action is not None:
            # Typed straight in rather than offered as one variable among
            # many: we know which box and we know the answer, so there is
            # nothing for a model to match and no reason to let it try.
            await self.steps.answer_by_hand(action, code)
        if not await self.steps.continue_on():
            return {"stopped_at": "no way forward"}
        return {}

    async def look(self, state: Filing) -> dict:
        """What kind of page is this: the claim, the summary, or the oath?

        Checked before anything is typed. EDD runs the claim over several
        pages and ends with a certification, and this is how the journey knows
        which one it is on rather than counting.
        """
        kind = ("declaration" if await self.steps.swears()
                else "form" if await self.steps.anything_to_fill()
                else "summary")
        self.steps.narrate("step", f"Reached {kind} page",
                           {"kind": kind, "url": await self.steps.where()})
        return {"kind": kind}

    async def fill_claim(self, state: Filing) -> dict:
        """Fill in whatever the record answers for, and leave the rest."""
        await self.steps.fill_form()
        return {"left_to_ask": len(await self.steps.still_wanted())}

    async def ask_a_field(self, state: Filing) -> dict:
        """Ask about exactly one box, then hand straight back to the graph.

        One question per visit, and that is the whole point. LangGraph re-runs
        a node from the top when it resumes, and matches answers to interrupts
        by their position in the node, so a loop that asked about several
        boxes shifted underneath itself. Once the first box was filled it left
        the list, the second question became question number one, and the
        answer meant for it was typed into whichever box was now first. That
        is how a separation reason ends up in somebody's name field.

        Asking once per visit pins the position at zero, so it cannot move.
        """
        wanted = await self.steps.still_wanted()
        if not wanted:
            return {"left_to_ask": 0}

        box = wanted[0]
        options = await self.steps.options_for(box.selector)
        answer = ask_person(
            "field", f"The form is asking for {box.description}",
            field=box.description, options=options)
        await self.steps.answer_by_hand(box, answer)
        return {"left_to_ask": len(wanted) - 1}

    async def move_on(self, state: Filing) -> dict:
        """Press whatever carries this page forward."""
        if not await self.steps.continue_on():
            return {"stopped_at": "no way forward"}
        return {"pages": state.get("pages", 0) + 1}

    async def check_answers(self, state: Filing) -> dict:
        """Read back what the portal stored and let them say if it is wrong.

        The last point a wrong answer can be caught: nothing else notices a
        value that is confidently in the wrong box.
        """
        stored = await self.steps.read_back()
        verdict = ask_person("review", "Does everything look right?",
                             options=[REVIEW_OK, REVIEW_WRONG], stored=stored)
        if verdict == REVIEW_WRONG:
            # A stop, not a correction. Nothing is submitted and the answers
            # stay on the portal unsigned, which is the honest outcome: there
            # is no path here that changes an answer and files it anyway.
            return {"stored": stored, "stopped_at": "correction"}
        await self.steps.continue_on()
        return {"stored": stored, "verdict": "ok"}

    async def human_signs(self, state: Filing) -> dict:
        """Only the claimant may certify. The agent stops for good here.

        Their browser is shown the real EDD page and their clicks are relayed
        into the session we signed in with. See `services/live/`.
        """
        ask_person("signature", "Only you can sign this claim")
        return {"stopped_at": "signature", "signed": True}

    # ------------------------------------------------------------- the graph

    def build(self) -> Any:
        from langgraph.graph import END, StateGraph

        graph = StateGraph(Filing)
        graph.add_node("start", self.start)
        graph.add_node("sign_in", self.sign_in)
        graph.add_node("wait_for_code", self.wait_for_code)
        graph.add_node("look", self.look)
        graph.add_node("fill_claim", self.fill_claim)
        graph.add_node("ask_a_field", self.ask_a_field)
        graph.add_node("move_on", self.move_on)
        graph.add_node("check_answers", self.check_answers)
        graph.add_node("human_signs", self.human_signs)

        graph.set_entry_point("start")
        graph.add_edge("start", "sign_in")
        graph.add_conditional_edges("sign_in", self._after_signing_in,
                                    {"sign_in": "sign_in",
                                     "wait_for_code": "wait_for_code",
                                     END: END})
        graph.add_edge("wait_for_code", "look")
        graph.add_conditional_edges("look", self._what_kind_of_page,
                                    {"fill_claim": "fill_claim",
                                     "check_answers": "check_answers",
                                     "human_signs": "human_signs",
                                     END: END})
        graph.add_edge("fill_claim", "ask_a_field")
        graph.add_conditional_edges("ask_a_field", self._still_to_ask,
                                    {"ask_a_field": "ask_a_field",
                                     "move_on": "move_on"})
        graph.add_edge("move_on", "look")
        # A wrong answer ends the filing rather than walking on to a signature.
        graph.add_conditional_edges("check_answers", self._after_checking,
                                    {"look": "look", END: END})
        graph.add_edge("human_signs", END)
        return graph

    # ------------------------------------------------------------- the edges

    @staticmethod
    def _after_signing_in(state: Filing) -> str:
        from langgraph.graph import END

        if state.get("stopped_at"):
            return END
        return "wait_for_code" if state.get("signed_in") else "sign_in"

    @staticmethod
    def _what_kind_of_page(state: Filing) -> str:
        from langgraph.graph import END

        if state.get("stopped_at"):
            return END
        return {"declaration": "human_signs",
                "summary": "check_answers"}.get(state.get("kind", ""),
                                                "fill_claim")

    @staticmethod
    def _still_to_ask(state: Filing) -> str:
        """Another box to ask about, or on to the next page."""
        return "ask_a_field" if state.get("left_to_ask", 0) > 0 else "move_on"

    @staticmethod
    def _after_checking(state: Filing) -> str:
        """Back to `look`, not straight to the signature.

        Going straight there would mean the filing stops for a signature
        because of *where it is* rather than because the page swears to
        anything, so an extra form page slipped in after the summary would
        be treated as a certification. Looking again makes the stop evidence.
        """
        from langgraph.graph import END

        return END if state.get("stopped_at") == "correction" else "look"
