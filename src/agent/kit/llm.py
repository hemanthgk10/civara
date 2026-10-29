"""The one door out to an AI model.

Every question the agent asks a model comes through here, including the ones
Stagehand asks on its own behalf. There is one door so there is one place to
check what leaves.

The check is about the claimant's privacy. The agent reads their pages, and a
review page prints their name, address and Social Security number straight
back at it. So their own details are blanked out of anything on its way to a
model, and then the result is read again to be sure the blanking worked. If
any of it survived, nothing is sent.

Screenshots never go at all. A picture of a page cannot be blanked out this
way, so it is refused instead.
"""

from __future__ import annotations

import os
from typing import Any

from stagehand._generated import models as sh

import logs

log = logs.get(__name__)

# Any model LiteLLM can reach works here: openai/..., bedrock/..., azure/...,
# gemini/..., ollama/... .
MODEL = os.environ.get("CIVARA_MODEL", "anthropic/claude-opus-5")

# LiteLLM retries these with backoff. Worth more here than in most places: a
# filing is holding a browser signed in to the portal, so a call that gives up
# on a passing provider hiccup costs the claimant that session. They would have
# to sign in again and wait for another one-time code.
RETRIES = int(os.environ.get("CIVARA_RETRIES", "3"))


class VisionLeak(RuntimeError):
    """A picture of a page was about to be sent to a model.

    Raised instead of sending it. The blanking works on text, so a screenshot
    would carry everything on the page past it.
    """


class EmptyAnswer(RuntimeError):
    """The model answered a structured question with nothing usable.

    Raised rather than passed on. Stagehand wants an object and we had none,
    and sending it nothing produced an error naming a schema field, which
    tells whoever reads it neither what went wrong nor where.
    """


class PIILeak(RuntimeError):
    """One of the citizen's own details was about to be sent to a model.

    Raised instead of sending it, which is why the blanking is checked rather
    than assumed. It means the masking missed something, so the answer is to
    stop, not to send it anyway.
    """


def scrubbed(text: str, vault: Any) -> str:
    """Blank the citizen's values out of some text, then check none are left.

    Masking and then looking again is the whole idea. A masker that quietly
    misses one reads exactly like a masker that worked.

    Raises:
        PIILeak: if any sensitive value survived. Let it propagate. A filing
            that stops can be picked up again; a disclosure cannot be undone.
    """
    cleaned = vault.mask(text)
    # Values shorter than four characters are not checked. The shortest ones
    # on this profile are a ZIP and a weekly pay figure, both right at that
    # line, and anything shorter would be a run of digits that turns up in
    # ordinary page text. Reporting those as a leak would stop every filing.
    survived = [v for v in vault.sensitive_renderings()
                if len(v) >= 4 and v in cleaned]
    if survived:
        raise PIILeak(
            f"{len(survived)} of the citizen's values survived masking and "
            f"were about to reach a model provider. Nothing was sent."
        )
    return cleaned


def _blocks(content) -> list[dict]:
    """Turn a message's content into plain dicts.

    Stagehand sends either one content block or a list of them, and each one
    may be a dict already or a pydantic object. The checks below read every
    block, so they need one shape to read.
    """
    items = content if isinstance(content, list) else [content]
    out: list[dict] = []
    for item in items:
        if isinstance(item, dict):
            out.append(item)
        elif hasattr(item, "model_dump"):
            dumped = item.model_dump()
            out.append(dumped if isinstance(dumped, dict) else {"value": dumped})
    return out


def _assert_no_images(messages: list[sh.LLMMessage]) -> None:
    """Refuse to send a screenshot, rather than trusting nobody asked for one.

    A page render carries everything on the page as pixels, which the masking
    cannot reach. So the rule is checked here instead of relied on upstream.
    """
    for message in messages:
        for block in _blocks(message.content):
            if block.get("type") == "image":
                raise VisionLeak(
                    "a screenshot was about to be sent to a model. A picture "
                    "of the page carries the claimant's details as pixels, "
                    "which the blanking cannot reach. Drop the screenshot, or "
                    "send it down a path somebody has reviewed for this."
                )


def _to_litellm(params, record: Any = None) -> list[dict]:
    """Convert Stagehand's messages into the shape LiteLLM speaks.

    Every message is blanked on the way through, and this is the only place
    that can happen. Stagehand writes the prompt itself, out of whatever is on
    the page, so nothing earlier in the code ever sees the text that is about
    to be sent.
    """
    out: list[dict] = []
    if params.system_prompt:
        # Blanked like any other message. Stagehand writes this one itself, so
        # none of the claimant's details should be in it, but "should" is not a
        # guarantee. This file exists to be the place the check cannot be
        # skipped, and skipping one of the two channels defeated that.
        said = params.system_prompt
        out.append({"role": "system",
                    "content": scrubbed(said, record) if record else said})
    for message in params.messages:
        text = "".join(b.get("text") or "" for b in _blocks(message.content))
        if record is not None:
            text = scrubbed(text, record)
        role = getattr(message.role, "value", message.role)
        out.append({"role": role, "content": text})
    return out


async def _generate(params, record: Any = None):
    """The function Stagehand calls whenever it wants to ask a model something.

    Stagehand takes this as its `model=` argument, which is what puts its own
    calls behind the same checks as ours. Nothing sends a screenshot, nothing
    sends the claimant's details, and both are checked here rather than
    promised elsewhere.
    """
    import time

    import litellm

    import metrics

    litellm.drop_params = True
    _assert_no_images(params.messages)
    started = time.monotonic()

    structured = isinstance(params, sh.LLMStructuredGenerateParams)
    kwargs: dict = {
        "model": MODEL,
        "messages": _to_litellm(params, record),
        "num_retries": RETRIES,
        "temperature": params.temperature if params.temperature is not None else 0,
    }
    if params.stop_sequences:
        kwargs["stop"] = params.stop_sequences
    if structured:
        shape = params.response_format.model_dump(by_alias=True)
        kwargs["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": shape.get("name") or "response",
                "schema": shape.get("schema") or shape.get("schema_") or {},
            },
        }

    try:
        response = await litellm.acompletion(**kwargs)
    except Exception:
        # Counted as a call above and, until now, invisible when it failed:
        # no latency, no tokens, no error anywhere.
        log.exception("the model call failed",
                      extra={"model": MODEL, "structured": structured})
        raise
    text = response.choices[0].message.content or ""

    block = sh.LLMMessageContentBlock(
        sh.LLMTextContent(type="text", text=text,
                          annotations=sh.LLMAnnotations()))
    counts = getattr(response, "usage", None)
    prompt_tokens = getattr(counts, "prompt_tokens", 0) or 0
    completion_tokens = getattr(counts, "completion_tokens", 0) or 0
    metrics.MODEL_SECONDS.observe(time.monotonic() - started)
    metrics.MODEL_TOKENS.labels(direction="in").inc(prompt_tokens)
    metrics.MODEL_TOKENS.labels(direction="out").inc(completion_tokens)
    common = {
        "role": sh.LLMRole.assistant,
        "content": [block],
        "stop_reason": response.choices[0].finish_reason,
        "usage": sh.LLMUsage(
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            # These two are optional on the model and required on the wire, so
            # they have to be zero rather than left out. We do not read them
            # back; they are here to keep the response valid.
            reasoning_tokens=0,
            cached_input_tokens=0,
        ),
    }
    if structured:
        import json

        from json_repair import repair_json

        # Stagehand requires an object here, so handing it nothing turns "the
        # model answered with nothing" into a schema complaint about
        # `structuredContent` that says neither what happened nor where. An
        # empty answer is worth stopping on, but it is worth stopping on
        # legibly.
        repaired = repair_json(text) if text.strip() else ""
        try:
            content = json.loads(repaired) if repaired else None
        except ValueError:
            content = None
        if not isinstance(content, dict):
            log.error("the model answered a structured question with nothing",
                      extra={"model": MODEL, "reply_length": len(text)})
            raise EmptyAnswer(
                "the model returned nothing usable for a structured question. "
                f"It sent {text[:120]!r}."
            )
        # The wire type is a generated alias; the check above is what makes
        # this safe to hand over.
        payload: Any = content

        return sh.LLMStructuredGenerateResult(
            **common,
            output_format="json_schema",
            # Models return slightly broken JSON often enough that repairing
            # it beats asking again. Repairing costs nothing; asking again
            # costs another call and another few seconds of somebody waiting.
            structured_content=payload,
        )
    return sh.LLMMessageGenerateResult(**common, output_format="text")


def stagehand_model(record: Any = None):
    """Build the function to hand to `Stagehand.create(model=...)`.

    The citizen's record is held onto here so the masking has something to
    look for. Called without one, the calls still come through this file and
    screenshots are still refused, but nothing gets blanked. That is only ever
    right before there is a record to blank, so passing one is the normal case.
    """
    if record is None:
        return _generate

    async def generate(params):
        return await _generate(params, record)

    return generate
