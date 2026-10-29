"""What a person can file, and with which agency.

It answers one question. They live in this state and this happened to them,
what can they file, and at what website? Read from `filings.yaml`, so a second
agency is a new entry in a file rather than a code change.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


class NothingToFile(LookupError):
    """No filing matches, or the one that matches is not built yet."""


class TooManyToFile(LookupError):
    """More than one filing matches, so a person has to choose."""


@dataclass(frozen=True)
class Filing:
    """One thing a person can file. Everything about it, in one place."""

    id: str
    what: str
    when: str
    state: str
    agency: str
    ready: bool = False
    website: str | None = None

    agent: str | None = None
    session_lasts_seconds: int = 600

    @classmethod
    def from_entry(cls, entry: dict) -> Filing:
        """Build one from a catalogue entry, ignoring keys we do not read."""
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in entry.items() if k in known})


class Catalog:
    """The list of filings, and the question worth asking it."""

    def __init__(self, filings: list[Filing]) -> None:
        self.filings = filings

    @classmethod
    def load(cls, path: str | Path) -> Catalog:
        """Read `filings.yaml`.

        Raises:
            FileNotFoundError: if the catalogue is missing.
        """
        entries = yaml.safe_load(Path(path).read_text()) or []
        return cls([Filing.from_entry(entry) for entry in entries])

    def resolve(self, *, state: str, when: str) -> Filing:
        """The one filing to actually start now.

        Raises:
            NothingToFile: nothing matches, or nothing that matches is built.
            TooManyToFile: several are ready, so they have to pick. Deliberately
                an error rather than a guess. Choosing which benefit somebody
                claims is not a decision to make on their behalf.
        """
        matches = [f for f in self.filings
                   if f.state == state and f.when == when]
        if not matches:
            raise NothingToFile(
                f"nothing on file for {when!r} in {state}")

        ready = [f for f in matches if f.ready]
        if not ready:
            names = ", ".join(f.what for f in matches)
            raise NothingToFile(
                f"{state} has {names} for {when!r}, but none is built yet")
        if len(ready) > 1:
            names = ", ".join(f.what for f in ready)
            raise TooManyToFile(f"they have to choose between: {names}")
        return ready[0]

    def by_id(self, filing_id: str) -> Filing:
        """One entry by name, for a caller that has already chosen.

        Raises:
            NothingToFile: if there is no such entry.
        """
        for filing in self.filings:
            if filing.id == filing_id:
                return filing
        known = ", ".join(f.id for f in self.filings)
        raise NothingToFile(f"no filing {filing_id!r}. Have: {known}")
