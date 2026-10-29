"""The model Stagehand asks, scripted instead of called over the network.

Stagehand hands a model an accessibility tree and an instruction, and wants
back a list of element ids each with a method and arguments. This answers that
one question from a handful of keyword rules, so the suite needs no API key
and everything else about Stagehand stays real. It still resolves those ids to
selectors, still substitutes the variables client-side, still performs the
actions, and still hands our code the same objects the live portal does.

That matters because the old double replaced Stagehand's whole page API with
Playwright's, and the two differ: `locator.first` is a method here and a
property there, `url` is a method, `evaluate` takes an expression and no
arguments, and there is no `mouse` or `keyboard` at all. Four live bugs hid in
that gap behind a green suite. Nothing about the page is imitated any more.

What is still a stand-in: deciding which box a value belongs in. A real model
does that by meaning; this counts shared words. That is where the double is now
weakest, and it is why `make live` still has to be run.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from stagehand._generated import models as sh

# Rows look like `[0-4] textbox: Username`, and sometimes
# `[0-9] scrollable, html`. An id, a role that may arrive with modifiers
# attached, and the label a person reads.
_ROW = re.compile(r"^\s*\[(\d+-\d+)\]\s+(.+)$", re.M)
_INSTRUCTION = re.compile(r"^instruction:\s*(.+)$", re.M)

# Stagehand lists the variables in its system prompt as
# `Available variables: %username% (the portal username), ...`, names and
# descriptions only. The values never appear, which is the whole point of
# handing Stagehand placeholders, and it means the stub can read what is on
# offer straight out of the prompt instead of being told separately.
_OFFERED = re.compile(r"%([A-Za-z0-9_.\-]+)%\s*\(([^)]*)\)")

# The roles worth offering. Everything else in the tree is scaffolding:
# body, form, heading, StaticText. Offering those would have the veto refuse
# them one by one for no reason.
_TYPING = {"textbox", "searchbox", "spinbutton", "textarea"}
_CHOOSING = {"select", "combobox", "listbox"}
_PRESSING = {"button", "link", "checkbox", "radio", "menuitem"}

# The "carry on" question asks for the control that goes forward and says, in
# so many words, not one that clears or cancels. Answering it with every button
# on the page left the right one being picked by document order, which is luck.
_GOES_BACK = re.compile(r"clear|cancel|back|sign out|start again|reset|quit",
                        re.I)


# What a box holds shows up as a nested child: a filled textbox has a
# StaticText under it, and a select marks its chosen option `[selected]`. So
# "is this still empty" is answerable from the tree, which is how a real model
# answers it too, but only if the indentation is kept.
_UNSET = re.compile(r"^[\s\-\u2013\u2014]*(select)?[\s\-\u2013\u2014]*$", re.I)


@dataclass(frozen=True)
class Seen:
    """One row of the accessibility tree Stagehand put in the prompt."""

    id: str
    role: str
    name: str
    holds: str = ""

    @property
    def empty(self) -> bool:
        return not self.holds or bool(_UNSET.match(self.holds))


def _rows(prompt: str) -> list[Seen]:
    """The rows of the current tree only.

    The prompt can carry earlier turns, and an id from a previous snapshot no
    longer resolves, Stagehand warns "could not be resolved to an XPath" and
    drops it. So read from the last tree in the prompt, not all of them.
    """
    cut = prompt.rfind("Accessibility Tree:")
    if cut >= 0:
        prompt = prompt[cut:]

    flat: list[tuple[int, str, str, str]] = []
    for line in prompt.splitlines():
        match = _ROW.match(line)
        if not match:
            continue
        rest = match.group(2).strip()
        role, _, name = rest.partition(":")
        flat.append((len(line) - len(line.rstrip("\n").lstrip()),
                     match.group(1),
                     role.split(",")[-1].strip().lower(),   # "scrollable, html"
                     name.strip()))

    out = []
    for i, (depth, node, role, name) in enumerate(flat):
        holds = ""
        for deeper, _, child_role, child_name in flat[i + 1:]:
            if deeper <= depth:
                break
            if child_role == "statictext" and not holds:
                holds = child_name
            if child_role == "option" and "[selected]" in child_name:
                holds = child_name.replace("[selected]", "").strip()
        out.append(Seen(id=node, role=role, name=name, holds=holds))
    return out


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) > 2}


def _asked_about(asked: str, row: Seen) -> bool:
    """Which rows this instruction is about.

    Keyed on the wording `steps.py` actually uses, which is a coupling with
    teeth: reword a question there and this stops recognising it, silently, and
    a filing stops on page one. That has happened, so it is worth knowing.
    """
    presses = row.role in _PRESSING
    if "signs in" in asked or "username" in asked:
        return True
    if "still empty" in asked or "already filled" in asked:
        return not presses and row.empty
    if "goes on to the next step" in asked or "carries on" in asked:
        # A button or a link; both move forward. But not the ones the
        # instruction rules out in its own wording.
        return presses and not _GOES_BACK.search(row.name)
    return not presses


def _argument(row: Seen, variables: dict[str, str]) -> list[str]:
    """The placeholder for whichever variable fits this box, if any.

    A dropdown gets nothing on purpose: which option a claim uses is the
    claimant's call, so the veto refuses an invented one and the journey asks.
    """
    if row.role in _CHOOSING or row.role in _PRESSING:
        return []
    wanted = _words(row.name)
    best, score = None, 0
    for name, said in variables.items():
        overlap = len(wanted & _words(f"{name} {said}"))
        if overlap > score:
            best, score = name, overlap
    # One shared word is enough: a box labelled "Username" shares exactly one
    # with the variable called username. The `%name%` form is what the real
    # model is told to use, and what the veto requires.
    return [f"%{best}%"] if best else []


def _method(row: Seen) -> str:
    if row.role in _PRESSING:
        return "click"
    return "selectOptionFromDropdown" if row.role in _CHOOSING else "fill"


def _reply(payload: dict) -> sh.LLMStructuredGenerateResult:
    """The same envelope `llm.py` builds, with the counters at zero."""
    text = json.dumps(payload)
    return sh.LLMStructuredGenerateResult(
        role=sh.LLMRole.assistant,
        content=[sh.LLMMessageContentBlock(
            sh.LLMTextContent(type="text", text=text,
                              annotations=sh.LLMAnnotations()))],
        stop_reason="stop",
        output_format="json_schema",
        structured_content=payload,
        usage=sh.LLMUsage(input_tokens=0, output_tokens=0, total_tokens=0,
                          reasoning_tokens=0, cached_input_tokens=0),
    )


def scripted_model():
    """Build the callback to hand `Stagehand.create(model=...)`."""

    async def generate(params):
        if not isinstance(params, sh.LLMStructuredGenerateParams):
            # Only `observe` is scripted. If something starts asking for prose
            # we want to find out here, not by acting on an empty answer.
            raise AssertionError(
                "the scripted model was asked for text, not a structure")

        prompt = "\n".join(
            b.text for message in params.messages
            for b in _blocks(message.content) if getattr(b, "text", None))
        said = _INSTRUCTION.search(prompt)
        asked = said.group(1).lower() if said else ""
        held = dict(_OFFERED.findall(params.system_prompt or ""))

        chosen = []
        for row in _rows(prompt):
            if row.role not in (_TYPING | _CHOOSING | _PRESSING):
                continue
            if not row.name:
                continue          # nothing to address it by
            if not _asked_about(asked, row):
                continue
            chosen.append({"elementId": row.id,
                           "description": row.name or row.role,
                           "method": _method(row),
                           "arguments": _argument(row, held)})
        return _reply({"elements": chosen})

    return generate


def _blocks(content):
    """Stagehand sends either one content block or a list of them."""
    if content is None:
        return []
    inner = getattr(content, "root", content)
    items = inner if isinstance(inner, list) else [inner]
    return [getattr(item, "root", item) for item in items]
