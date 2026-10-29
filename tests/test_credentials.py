"""Whose login is it.

The defect these exist for: the credential reference used to live on the
*filing* entry in `filings.yaml`, which is the agency catalogue, one entry
per government portal, read identically by every citizen. So the structure said
"there is one login for CA EDD", and two claimants filing California
unemployment would both have signed in as `claimant1`, each landing in the
other's claim.

No value in that config file could have been right, so these tests assert the
shape rather than a value: two citizens, two logins, no shared variable.
"""

from __future__ import annotations

import pytest

from agent.kit.record.credentials import EnvCredentials
from agent.kit.record.secrets import MissingLogin, Secret, Vault
from tests.conftest import write_profile


@pytest.fixture
def store(monkeypatch) -> EnvCredentials:
    monkeypatch.setenv("CIVARA_LOGIN_MARIA_CA_UNEMPLOYMENT_USERNAME", "maria99")
    monkeypatch.setenv("CIVARA_LOGIN_MARIA_CA_UNEMPLOYMENT_PASSWORD", "theirs")
    monkeypatch.setenv("CIVARA_LOGIN_DIEGO_CA_UNEMPLOYMENT_USERNAME", "diego42")
    monkeypatch.setenv("CIVARA_LOGIN_DIEGO_CA_UNEMPLOYMENT_PASSWORD", "diego-pw")
    return EnvCredentials()


@pytest.fixture
def two_citizens(tmp_path):
    (tmp_path / "profile").mkdir()
    return (
        write_profile(tmp_path, "maria",
                      logins={"ca-unemployment": "maria/ca-unemployment"}),
        write_profile(tmp_path, "diego",
                      logins={"ca-unemployment": "diego/ca-unemployment"}),
    )


class TestTwoCitizensOneAgency:
    def test_they_get_different_logins(self, two_citizens, store):
        """The defect, asserted. Same agency, same catalogue entry, and the
        two of them must not share a credential."""
        maria, diego = two_citizens
        one = Vault.load(maria, filing_id="ca-unemployment", store=store)
        other = Vault.load(diego, filing_id="ca-unemployment", store=store)

        # Asserted through `login_variables`, which is what the agent is
        # actually given, not through an accessor kept alive by this test.
        assert one.login_variables()["username"]["value"] == "maria99"
        assert other.login_variables()["username"]["value"] == "diego42"
        assert (one.login_variables()["password"]["value"]
                != other.login_variables()["password"]["value"])

    def test_the_catalogue_cannot_name_a_login_any_more(self):
        """The field is gone, not merely unused, so it cannot come back by
        somebody filling it in again."""
        from services.catalog import Filing

        assert "username_from" not in Filing.__dataclass_fields__
        assert "password_from" not in Filing.__dataclass_fields__


class TestSecretsStayOpaque:
    def test_a_secret_is_named_for_whose_it_is(self):
        """So a leaked repr says which citizen, not just which variable."""
        held = Secret("maria/ca-unemployment/password", "maria-pw")
        assert repr(held) == "<secret:maria/ca-unemployment/password>"
        assert "maria-pw" not in f"{held}" and "maria-pw" not in str(held)

    def test_neither_password_survives_redaction(self, two_citizens, store):
        maria, _ = two_citizens
        vault = Vault.load(maria, filing_id="ca-unemployment", store=store)
        assert "theirs" not in vault.redact("the password is theirs")


class TestNoLoginOnFile:
    def test_an_unconnected_agency_is_refused(self, two_citizens, store):
        """They have no handle for this one, so there is nothing to try."""
        maria, _ = two_citizens
        with pytest.raises(MissingLogin, match="ny-unemployment"):
            Vault.load(maria, filing_id="ny-unemployment", store=store)

    def test_a_handle_the_store_cannot_resolve_is_refused(self, tmp_path, store):
        """Their record claims a login we cannot produce. Better here than on
        the portal's sign-in page."""
        (tmp_path / "profile").mkdir()
        path = write_profile(tmp_path, "maria",
                             logins={"ca-unemployment": "nobody/nowhere"})
        with pytest.raises(MissingLogin, match="CIVARA_LOGIN_NOBODY_NOWHERE"):
            Vault.load(path, filing_id="ca-unemployment", store=store)

    def test_loading_the_record_alone_needs_no_login(self, two_citizens, store):
        """`_state()` reads their record without filing anything."""
        maria, _ = two_citizens
        vault = Vault.load(maria)
        assert vault.resolve("identity.mailing_state") == "CA"


class TestTheModelNeverSeesTheLogins:
    def test_logins_are_not_profile_fields(self, two_citizens, store):
        """`manifest()` is exactly the list of keys handed to the model. A
        `logins:` section read as an ordinary section would put
        `logins.ca-unemployment` in it.
        """
        maria, _ = two_citizens
        vault = Vault.load(maria, filing_id="ca-unemployment", store=store)

        offered = vault.form_variables()
        assert not any("login" in name for name in offered)
        assert not any("login" in spec["description"] for spec in offered.values())


class TestVariableNaming:
    def test_a_handle_becomes_one_prefix(self):
        assert EnvCredentials.variable("maria/ca-unemployment") == \
            "CIVARA_LOGIN_MARIA_CA_UNEMPLOYMENT"

    def test_two_citizens_never_collide(self):
        assert EnvCredentials.variable("maria/x") != EnvCredentials.variable("diego/x")


class TestTheServiceRefusesEarly:
    """No browser is opened for an agency they have not connected.

    Where this used to fail is the point: `vault.secret("password")` raised
    from inside `_sign_in`, so a claimant with no login got a Chromium launched,
    a portal loaded, and a crash on the sign-in page. The refusal belongs
    before any of that.
    """

    def test_no_session_is_acquired(self, service, root, sessions):
        from agent.kit.record.secrets import MissingLogin

        # Their record keeps its handle for `fixture` and loses the other one.
        write_profile(root, "maria", logins={"fixture": "maria/fixture"})

        before = sessions.count
        with pytest.raises(MissingLogin, match="fixture_other"):
            service.create(filing_id="fixture_other")
        assert sessions.count == before

    def test_the_connected_agency_still_works(self, service, root, sessions):
        write_profile(root, "maria", logins={"fixture": "maria/fixture"})
        run = service.create(filing_id="fixture")
        assert run.id
