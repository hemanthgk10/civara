"""Screenshots must not carry their data.

The defect these pin down: `_capture` wrote a raw PNG of whatever page the run
ended on, and a run that stops on the review page renders their SSN as ordinary
text. 723 of those were sitting in `.civara/`.

The review page is fetched directly here rather than reached by filing, because
the redaction has nothing to do with how you arrive.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.kit.browser.capture import LAYER_ID, redacted_screenshot
from agent.kit.record.secrets import Vault
from tests.conftest import ROOT, STORED

SSN = "123-45-6789"


@pytest.fixture
def review(portal):
    """The review page, printing their SSN back at them as plain markup."""
    STORED.update({"full_name": "Maria Elena Castillo", "ssn": SSN,
                   "employer": "Brightline Logistics Inc."})
    return f"{portal}/review"


@pytest.fixture
def values():
    return Vault.load(ROOT / "profile" / "maria.yaml").sensitive_renderings()


class TestRedactedScreenshot:
    async def test_it_covers_a_value_the_portal_printed_back(
            self, page, review, values, tmp_path):
        """The case that leaked: markup, not a form field, so `perceive()` never
        saw it."""
        await page.goto(review, wait_until="domcontentloaded")
        assert SSN in await page.evaluate("(() => document.body.innerText)()")

        shot = tmp_path / "redacted.png"
        covered = await redacted_screenshot(page, shot, values)

        assert covered is not None, "it refused to write anything"
        assert covered >= 1, "their SSN was on screen and nothing was covered"
        assert shot.exists()

    async def test_the_overlay_is_taken_down_again(
            self, page, review, values, tmp_path):
        """A layer left behind would blacken every later screenshot, including
        the live signature page they are shown."""
        await page.goto(review, wait_until="domcontentloaded")
        await redacted_screenshot(page, tmp_path / "a.png", values)

        left = await page.evaluate(
            f"(() => document.getElementById('{LAYER_ID}') !== null)()")
        assert left is False

    async def test_the_page_looks_different_with_their_data_covered(
            self, page, review, values, tmp_path):
        """Bytes rather than pixels: cheap, and it cannot pass vacuously."""
        await page.goto(review, wait_until="domcontentloaded")

        plain = tmp_path / "plain.png"
        await redacted_screenshot(page, plain, [])
        masked = tmp_path / "masked.png"
        await redacted_screenshot(page, masked, values)

        assert plain.read_bytes() != masked.read_bytes()

    async def test_nothing_sensitive_on_the_page_covers_nothing(
            self, page, values, tmp_path):
        await page.goto("about:blank", wait_until="domcontentloaded")
        assert await redacted_screenshot(page, tmp_path / "b.png", values) == 0

    async def test_a_short_value_is_ignored(self, page, review, tmp_path):
        """A stored `1` would otherwise black out every digit on screen."""
        assert await redacted_screenshot(page, tmp_path / "c.png", ["1"]) == 0

    async def test_it_writes_nothing_when_it_cannot_redact(self, page, tmp_path):
        """Fail closed. A missing screenshot costs minutes; a raw one is their
        identity on a disk."""
        shot = tmp_path / "never.png"
        await page.close()

        assert await redacted_screenshot(page, shot, [SSN]) is None
        assert not shot.exists()


class TestRunCapture:
    async def test_a_run_stopping_on_the_review_page_redacts_its_screenshot(
            self, service, tmp_path):
        """End to end: the exact path that leaked."""
        from agent.agents.edd_ca import REVIEW_WRONG
        from tests.conftest import drive

        run = service.create(filing_id="fixture", artifacts=tmp_path)
        await drive(run, {"review": REVIEW_WRONG})

        assert run.stopped_at == "correction"
        assert run.screenshot is not None and Path(run.screenshot).exists()

        covered = [e for e in run.log.events
                   if e.data.get("redacted_regions")]
        assert covered, "it saved a screen without covering anything"
        assert covered[0].data["redacted_regions"] >= 1
