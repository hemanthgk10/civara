"""Finds a citizen's login for one particular agency.

Their record holds a handle, never a password. This is what turns that handle
into the username and password the agent types in, which keeps the passwords
themselves out of every file anybody reads.

Reading them from the environment is the development version. Swapping in a
real secret store means replacing this one file, and nothing else changes.
"""

from __future__ import annotations

import os
import re
from typing import Protocol, runtime_checkable

from agent.kit.record.secrets import MissingLogin, Secret


@runtime_checkable
class CredentialStore(Protocol):
    """Resolves one handle into the two secrets needed to sign in."""

    def fetch(self, ref: str) -> tuple[Secret, Secret]: ...


class EnvCredentials:
    """Reads a handle out of the environment."""

    PREFIX = "CIVARA_LOGIN"

    def fetch(self, ref: str) -> tuple[Secret, Secret]:
        """The username and password behind one handle.

        Raises:
            MissingLogin: if either variable is unset. Their record claims a
                login we cannot produce, which is not something to discover
                halfway through a filing.
        """
        base = self.variable(ref)
        found = {}
        for role in ("username", "password"):
            value = os.environ.get(f"{base}_{role.upper()}")
            if not value:
                raise MissingLogin(
                    f"no {role} for {ref!r}: set {base}_{role.upper()}")
            # Named for the handle, so even a leaked repr says whose login it
            # is, as in `<secret:maria/ca-unemployment/password>`.
            found[role] = Secret(f"{ref}/{role}", value)
        return found["username"], found["password"]

    # `person/agency`, lowercase, hyphens allowed inside either part.
    HANDLE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*/[a-z0-9]+(?:-[a-z0-9]+)*$")

    @classmethod
    def variable(cls, ref: str) -> str:
        """The environment variable prefix for a handle.

        The shape is checked rather than assumed, because the name is built by
        replacing runs of punctuation with `_` and upper-casing, so two
        different handles can land on one variable and two citizens then share
        a login. `maria.lopez/ca-unemployment` and `maria_lopez/ca-unemployment`
        both used to become CIVARA_LOGIN_MARIA_LOPEZ_CA_UNEMPLOYMENT, which is
        the exact failure the per-citizen credential design exists to prevent,
        reintroduced by the naming rather than by the config shape.

        Refusing anything but the canonical shape removes those. It does not
        make the mapping injective in full, since `a-b/c` and `a/b-c` still
        meet,
        so a handle is a thing to allocate, not to let anyone type freely.
        """
        if not cls.HANDLE.match(ref):
            raise MissingLogin(
                f"{ref!r} is not a usable login handle: it has to read "
                "`person/agency`, lowercase, with hyphens inside either part "
                "and nothing else, or two handles can end up sharing a login")
        cleaned = ref.replace("/", "_").replace("-", "_").upper()
        return f"{cls.PREFIX}_{cleaned}"
