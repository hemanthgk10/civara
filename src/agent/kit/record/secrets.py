"""Holds a citizen's own details, and their logins.

Everything the agent knows about a person lives here: their name, address, date
of birth, Social Security number, and who they last worked for.

A model is only ever told the names of these fields, never the values. A value
is handed over at the moment it is about to be typed and nowhere else, which is
what keeps any of it out of a prompt.

This is also what knows how to hide those values again: blanked out of anything
we log or show on screen, and blacked out of a screenshot.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import yaml

if TYPE_CHECKING:                       # a type only, no runtime import, so
    from agent.kit.record.credentials import (
        CredentialStore,  # credentials.py may import
    )


class MissingLogin(LookupError):
    """We do not hold this citizen's login for this agency."""


def renderings(value: Any) -> list[str]:
    """Every form a stored value plausibly takes on a page."""
    text = str(value)
    forms = {text}
    if isinstance(value, bool):
        pass
    elif isinstance(value, (int, float)):
        forms.add(f"{value:,}")
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        date = dt.date.fromisoformat(text)
        forms.update({date.strftime("%m/%d/%Y"), date.strftime("%m-%d-%Y"),
                      date.strftime("%-m/%-d/%Y"),
                      # Written out, which is how a summary page prints a date
                      # of birth more often than not, and a form this list
                      # did not know meant the date reached the model in clear
                      # and stayed legible in the saved screenshot.
                      date.strftime("%B %-d, %Y"), date.strftime("%-d %B %Y"),
                      date.strftime("%m/%d/%y")})
    return sorted(forms, key=len, reverse=True)


class Secret:
    """A password or username that will not print itself.

    It shows as `<secret:name>` everywhere, in logs, prompts and f-strings, so a
    stray line cannot leak one. Only `reveal()` returns the real value, and
    only the code about to type it calls that."""

    __slots__ = ("_name", "_value")

    def __init__(self, name: str, value: str) -> None:
        self._name = name
        self._value = value

    @property
    def name(self) -> str:
        return self._name

    def reveal(self) -> str:
        """Return the real value. Executor-only, immediately before use."""
        return self._value

    def __repr__(self) -> str:
        return f"<secret:{self._name}>"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return repr(self)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and self._name == other._name

    def __hash__(self) -> int:
        return hash(("Secret", self._name))

    def __bool__(self) -> bool:
        return bool(self._value)


@runtime_checkable
class VaultLike(Protocol):
    """Everything a filing asks of a citizen's record, and nothing more.

    It listed ten methods until mypy pointed out that it did not mention the
    two the agent actually calls. Half of the rest had lost their callers when
    `map_fields` and the corrections went, and were being kept alive by the
    tests that tested them.
    """

    def login_variables(self) -> dict[str, dict[str, str]]: ...
    def form_variables(self) -> dict[str, dict[str, str]]: ...
    def resolve(self, key: str) -> Any: ...
    def mask(self, text: str) -> str: ...
    def redact(self, text: str) -> str: ...
    def sensitive_renderings(self) -> list[str]: ...


@dataclass(frozen=True)
class Field:
    """One profile field, described without disclosing its value."""

    key: str
    value: Any
    sensitive: bool



class Vault:
    """Loads a citizen profile and holds credentials."""

    def __init__(self, fields: dict[str, Field], secrets: dict[str, Secret]) -> None:
        self._fields = fields
        self._secrets = secrets

    # ---------------------------------------------------------------- loading

    @classmethod
    def load(
        cls,
        profile_path: str | Path,
        *,
        filing_id: str | None = None,
        store: CredentialStore | None = None,
    ) -> Vault:
        """Load a citizen profile, plus *their* login for one filing.

        Raises:
            MissingLogin: if a filing is named and their record has no handle for
                it, or the store cannot resolve the one it has.
        """
        raw = yaml.safe_load(Path(profile_path).read_text())
        sensitive = set(raw.pop("sensitive", []) or [])
        logins = raw.pop("logins", None) or {}

        fields: dict[str, Field] = {}
        for section, body in raw.items():
            if not isinstance(body, dict):
                continue
            for name, value in body.items():
                key = f"{section}.{name}"
                fields[key] = Field(key=key, value=value, sensitive=key in sensitive)

        # Forms ask for one address line far more often than four. Compose it
        # from parts we already hold. Derived from stored data, never invented.
        parts = ("identity.mailing_street", "identity.mailing_city",
                 "identity.mailing_state", "identity.mailing_zip")
        if all(part in fields for part in parts):
            street, city, state, postcode = (fields[p].value for p in parts)
            fields["identity.mailing_address"] = Field(
                key="identity.mailing_address",
                value=f"{street}, {city}, {state} {postcode}",
                sensitive=any(fields[p].sensitive for p in parts),
            )

        unknown = sensitive - set(fields)
        if unknown:
            raise ValueError(
                f"profile marks unknown keys as sensitive: {sorted(unknown)}"
            )

        secrets: dict[str, Secret] = {}
        if filing_id is not None:
            ref = logins.get(filing_id)
            if not ref:
                raise MissingLogin(
                    f"{Path(profile_path).stem} has no login on file for "
                    f"{filing_id!r}. Has: {sorted(logins) or 'none'}")
            if store is None:
                # Asking for a filing's login and passing nothing to fetch it
                # from used to hand back a vault with no secrets at all. The
                # filing then signed in with no variables, refused whatever
                # came back, and diagnosed itself as "no way forward". Worse,
                # worse, `mask` and `redact` no longer knew the password
                # existed, so the check that nothing sensitive reaches a model
                # stopped covering it.
                raise MissingLogin(
                    f"asked for the {filing_id!r} login but given nowhere to "
                    "fetch it from")
            secrets["username"], secrets["password"] = store.fetch(str(ref))

        return cls(fields, secrets)


    # ------------------------------------------------ what Stagehand is given

    def login_variables(self) -> dict[str, dict[str, str]]:
        """The login, as Stagehand variables.

        Stagehand shows the model only the *names*, gets back `%username%` and
        `%password%` as the values to type, and substitutes the real ones in
        the browser. So neither ever appears in a prompt. The same guarantee
        the old `map_fields` gave, without the code.
        """
        out: dict[str, dict[str, str]] = {}
        for role in ("username", "password"):
            if role in self._secrets:
                out[role] = {"value": self._secrets[role].reveal(),
                             "description": f"the portal {role}"}
        return out

    def form_variables(self) -> dict[str, dict[str, str]]:
        """Everything on file, as Stagehand variables.

        Sensitive values are included, because they have to be. Something has
        to type them. Only their names and descriptions are ever sent to a
        model.

        Where a value has more than one honest form, such as a date written
        either way round, each is offered under its own name and the model picks by
        description. It has to work that way: the model never sees a value, so
        it cannot tell that our `1981-04-17` is the box's `04/17/1981`.

        Nothing is guessed. Matching a person's own words onto an agency's
        dropdown option is legally consequential and stays a question for them.
        """
        out: dict[str, dict[str, str]] = {}
        for field in self._fields.values():
            name = field.key.replace(".", "_")
            said = _in_words(field.key)
            out[name] = {"value": str(field.value), "description": said}
            for suffix, value, described in _other_forms(field):
                out[f"{name}_{suffix}"] = {"value": value,
                                           "description": f"{said}, {described}"}
        return out

    # ------------------------------------------------- what the planner sees

    # ------------------------------------------------ what the executor gets

    def resolve(self, key: str) -> Any:
        """Resolve a reference to its value. Called only at the point of typing."""
        try:
            return self._fields[key].value
        except KeyError:
            raise KeyError(
                f"no profile field {key!r}. Available: {sorted(self._fields)}"
            ) from None

    # ------------------------------------------------------------ log safety

    def redact(self, text: str) -> str:
        """Scrub sensitive values and credentials out of arbitrary text."""
        for field in self._fields.values():
            if field.sensitive and isinstance(field.value, (str, int, float)):
                for form in renderings(field.value):
                    text = text.replace(form, f"<redacted:{field.key}>")
        for secret in self._secrets.values():
            text = text.replace(secret.reveal(), repr(secret))
        return text

    def sensitive_renderings(self) -> list[str]:
        """Every rendering of every value that must not appear in an
        artifact.
        """
        out: list[str] = []
        for field in self._fields.values():
            if field.sensitive and isinstance(field.value, str | int | float):
                out.extend(renderings(field.value))
        for secret in self._secrets.values():
            out.append(secret.reveal())
        return list(dict.fromkeys(out))

    def mask(self, text: str) -> str:
        """Replace sensitive values with dots, for surfaces the citizen
        sees.
        """
        for field in self._fields.values():
            if field.sensitive and isinstance(field.value, (str, int, float)):
                for form in renderings(field.value):
                    text = text.replace(form, "•" * len(form))
        for secret in self._secrets.values():
            text = text.replace(secret.reveal(), "•" * len(secret.reveal()))
        return text


def _other_forms(field: Field) -> list[tuple[str, str, str]]:
    """The other honest ways this value gets written on a form.

    Dates only, and that is not a guess about what portals want: a date of
    birth is held as `1981-04-17` and typed as `04/17/1981`, and this project
    already leaked one because the two forms were not tracked together.

    A state code written out in full lived here too, and went: nothing we file
    with asks for a state. It comes back the day something does, and it is a
    lookup table as it was then. Reference data, not a judgement.
    """
    text = str(field.value)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return []
    date = dt.date.fromisoformat(text)
    return [("us", date.strftime("%m/%d/%Y"), "written month/day/year")]


# What a form calls the things we hold. Only spelling out our own shorthand,
# nothing here is a guess about any portal.
IN_WORDS = {
    "ssn": "social security number",
    "dob": "date of birth",
    "employer_name": "most recent employer",
    "gross_weekly_pay": "gross weekly pay before deductions",
    "separation_reason_verbatim": "reason for leaving the job, in their words",
    "able_and_available_full_time": "able and available to work full time",
    "work_search_this_week": "work search this week",
    "mailing_street": "street address",
    "mailing_zip": "zip code",
}


def _in_words(key: str) -> str:
    """`identity.ssn` -> "identity: social security number".

    The model matches a field's label against these, so shorthand only we
    would recognise gets spelled out. `identity: ssn` matches nothing on a
    page that says "Social Security number".
    """
    section, _, name = key.partition(".")
    said = IN_WORDS.get(name, name.replace("_", " "))
    return f"{section}: {said}"
