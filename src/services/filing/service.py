"""Starts filings and keeps track of them.

The only way into this package. It works out which agency to file with from
the citizen's own record, finds that agency's agent, and hands back a filing
the caller can watch.

It owes nothing to HTTP: the tests come in the same way the web service does,
which is what lets a whole filing be driven without a web server.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent.kit.browser.session import Sessions
from agent.kit.record.credentials import CredentialStore, EnvCredentials
from agent.kit.record.secrets import Vault
from agent.registry import agent_named
from services.catalog import Catalog
from services.filing.run import FilingRun


class FilingService:
    """Where a filing begins."""

    def __init__(self, sessions: Sessions, *, root: str | Path,
                 artifacts: str | Path, profile: str = "maria",
                 credentials: CredentialStore | None = None,
                 checkpointer: Any = None) -> None:
        self._sessions = sessions
        self._root = Path(root)
        self._artifacts = Path(artifacts)
        self._profile = profile
        # Injected for the same reason the browser is: the thing that holds a
        # citizen's passwords is what a deployment replaces.
        self._credentials: CredentialStore = credentials or EnvCredentials()
        # Where a paused filing is written down. None means it lives only in
        # this process and a restart loses it. See design.md.
        self._checkpointer = checkpointer
        self._runs: dict[str, FilingRun] = {}
        self._catalog = Catalog.load(self._root / "filings.yaml")

    @property
    def catalog(self) -> Catalog:
        return self._catalog

    def _state(self) -> str:
        """Which state they live in, from their own record.

        This is the point of the catalogue: nobody has to say which agency to
        use. It used to be a parameter on `POST /runs`, which meant a browser
        chose the government agency.
        """
        record = Vault.load(self._root / "profile" / f"{self._profile}.yaml")
        return str(record.resolve("identity.mailing_state"))

    def create(
        self,
        *,
        when: str = "job_loss",
        filing_id: str | None = None,
        watch_for_signature: bool = False,
        poll_seconds: float = 5.0,
        session_seconds: float | None = None,
        artifacts: Path | None = None,
    ) -> FilingRun:
        """Build a filing without starting it.

        `when` is the life event they reported. The agency follows from that
        and the state on their record; `filing_id` is only for a caller that
        has already chosen between two options.

        `session_seconds` overrides how long the catalogue says the portal
        keeps them signed in. It exists for the same reason `poll_seconds`
        does: a test about what happens when that time runs out should not
        have to wait it out.

        Raises:
            NothingToFile: nothing matches, or nothing that matches is built.
            TooManyToFile: several match and a person has to choose.
            NoSuchAgent: the entry names an agent nothing implements.
            MissingLogin: they have not connected that agency yet.
        """
        filing = (self._catalog.by_id(filing_id) if filing_id
                  else self._catalog.resolve(state=self._state(), when=when))
        target = {"id": filing.id, "what": filing.what, "agency": filing.agency,
                  "website": filing.website,
                  "session_lasts_seconds": (session_seconds
                                            if session_seconds is not None
                                            else filing.session_lasts_seconds)}

        run = FilingRun(
            target=target,
            secrets=Vault.load(self._root / "profile" / f"{self._profile}.yaml",
                               filing_id=filing.id, store=self._credentials),
            sessions=self._sessions,
            agent_class=agent_named(filing.agent),
            checkpointer=self._checkpointer,
            artifacts=Path(artifacts) if artifacts else self._artifacts,
            watch_for_signature=watch_for_signature,
            poll_seconds=poll_seconds,
        )
        self._runs[run.id] = run
        return run

    def start(self, **kwargs: Any) -> FilingRun:
        """Build a filing and set it going. Returns at once."""
        run = self.create(**kwargs)
        run.launch()
        return run

    def get(self, run_id: str) -> FilingRun:
        """One filing by id.

        Raises:
            KeyError: if this process has no filing with that id.
        """
        try:
            return self._runs[run_id]
        except KeyError:
            raise KeyError(f"no run {run_id!r}") from None

    def list(self) -> list[FilingRun]:
        return list(self._runs.values())
