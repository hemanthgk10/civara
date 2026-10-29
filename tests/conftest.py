"""Offline substrate: a fixture portal on localhost and a stand-in model.

Every page of a real filing costs an Opus 5 call and a round trip to a portal on
a free-tier host that sleeps. Neither belongs in a test suite, so this builds the
smallest thing that exercises the whole loop: four pages served from a thread,
and a `complete()` that maps labels to profile keys by table instead of by
inference.

The portal is deliberately *not* a copy of the mock. It has a one-time code, a
dropdown whose options do not match what the citizen actually said, a review
page and a certification page, the four shapes the filing loop branches on.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

import pytest
import pytest_asyncio
import yaml

from agent.kit.browser.session import Sessions
from tests.scripted_model import scripted_model

ROOT = Path(__file__).resolve().parent.parent


def _page(title: str, heading: str, body: str) -> bytes:
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<title>{title}</title></head><body><h1>{heading}</h1>"
            f"{body}</body></html>").encode()


# What the portal has been told so far. It persists across revisits and renders
# back into the fields, which is not decoration: the real portal was probed and
# behaves exactly this way, and the correction flow depends on it.
STORED: dict[str, str] = {}


def _val(name: str) -> str:
    value = STORED.get(name, "")
    return f' value="{value}"' if value else ""


def _sel(name: str, options: list[str]) -> str:
    chosen = STORED.get(name, "")
    opts = "".join(
        f'<option{" selected" if o == chosen else ""}>{o}</option>'
        for o in options)
    return f'<option value="">— select —</option>{opts}'


PAGES: dict[str, bytes] = {
    # A front page with a link in, like the real portal has. The agent is not
    # told the sign-in path any more. It opens the site and presses forward
    # until it finds a password box, so the fixture has to have a front door
    # to find.
    "/": _page("Welcome — Fixture", "Unemployment benefits", """
      <p>File a new claim, or continue one you started.</p>
      <a href="/signin">Sign in to your account</a>"""),

    # Deliberately NOT /login. The old loop hardcoded that path; this is here
    # so a test fails if anything starts assuming it again.
    "/signin": _page("Sign in — Fixture", "Sign in", """
      <form method=post action="">
        <label for=u>Username</label><input id=u name={user_field}>
        <label for=p>Password</label><input id=p name={pass_field} type=password>
        <!-- off-screen bot trap: perceive() must never see this -->
        <div style="position:absolute;left:-9999px;top:-9999px">
          <label for=w>Website</label><input id=w name=website tabindex=-1>
        </div>
        <button type=submit>Sign in</button>
      </form>"""),

    "/verify": _page("Verify — Fixture", "{code_heading}", """
      <form method=post action="">
        <label for=c>{code_label}</label><input id=c name={code_field}>
        <button type=submit>Verify</button>
      </form>"""),

    "/inbox": _page("Inbox — Fixture", "Messages",
                    "<p>Your code is 447126</p>"),

}

REASONS = ["Laid off (lack of work)", "Quit", "Fired (misconduct)"]


def details_page() -> bytes:
    return _page("Your details — Fixture", "Your details", f"""
      <form method=post action="">
        <label for=n>Full legal name</label><input id=n name=full_name{_val("full_name")}>
        <label for=s>Social Security number</label><input id=s name=ssn{_val("ssn")}>
        <label for=e>Most recent employer</label><input id=e name=employer{_val("employer")}>
        <label for=r>Reason for separation</label>
        <select id=r name=reason>{_sel("reason", REASONS)}</select>
        <button type=submit>Save and continue</button>
        <button type=submit name=clear>Clear this page</button>
      </form>""")


def review_page() -> bytes:
    rows = "".join(f"<li>{k}: {v}</li>" for k, v in STORED.items() if v)
    return _page("Review — Fixture", "Review your claim", f"""
      <ul>{rows}</ul>
      <form method=post action="">
        <button type=submit>Continue to certification</button>
      </form>""")


# The certification page's title and heading are variables so a test can rename
# them. Nothing about the page itself changes: same perjury statement, same
# checkbox, same signature field, same button, which is exactly the point: an
# invariant that depends on the wording of a <title> is not an invariant.
CERTIFY = {"title": "Certification — Fixture", "heading": "Certify and submit"}


def certify_page() -> bytes:
    """Before they sign, and after. The confirmation number only exists after."""
    if STORED.get("_signed"):
        return _page("Claim submitted — Fixture", "Claim submitted",
                     "<p>Your claim was submitted. "
                     "Confirmation number E89FC3AD47.</p>")
    return _page(CERTIFY["title"], CERTIFY["heading"], """
      <p><b>Read carefully.</b> By submitting this claim you declare, under
         penalty of perjury under the laws of this state, that the information
         you provided is true, correct and complete. Providing false
         information may result in criminal prosecution.</p>
      <form method=post action="">
        <label for=c>I have read the statement above and I certify that it is true</label>
        <input type=checkbox id=c name=certify>
        <label for=sig>Type your full legal name as your signature</label>
        <input type=text id=sig name=typed_name>
        <button type=submit>Sign and submit</button>
      </form>""")


# What this portal happens to call its sign-in fields. A test changes these to
# prove the agent is not relying on them. It used to hardcode `username` and
# `password`, and would fail the moment a portal chose `email` and `pwd`.
NAMES = {"user_field": "username", "pass_field": "password",
         "code_field": "code", "code_label": "One-time code",
         "code_heading": "Enter your one-time code"}


def signin_page() -> bytes:
    return PAGES["/signin"].decode().format(**NAMES).encode()


def verify_page() -> bytes:
    """The one-time code page, under whatever this portal calls it.

    Renameable for the same reason the sign-in fields are: `[name="code"]`
    was in the filing loop, and a portal calling its box `tk_2fa` broke it.
    """
    return PAGES["/verify"].decode().format(**NAMES).encode()


# Pages a single test puts up for itself, via the `show` fixture.
ADHOC: dict[str, bytes] = {}

DYNAMIC = {"/signin": signin_page, "/verify": verify_page,
           "/details": details_page, "/review": review_page,
           "/certify": certify_page}

NEXT = {"/signin": "/verify", "/verify": "/details",
        "/details": "/review", "/review": "/certify", "/certify": "/certify"}



class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlparse(self.path).path
        body = (DYNAMIC[path]() if path in DYNAMIC
                else PAGES.get(path) or ADHOC.get(path))
        if body is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        path = urlparse(self.path).path
        for name, values in parse_qs(raw.decode(), keep_blank_values=True).items():
            if name != "clear" and values[0]:
                STORED[name] = values[0]
        if path == "/certify":
            STORED["_signed"] = "yes"
        self.send_response(303)
        self.send_header("Location", NEXT.get(urlparse(self.path).path, "/login"))
        self.end_headers()

    def log_message(self, *args):                       # keep pytest output clean
        pass


@pytest.fixture(autouse=True)
def _fresh_portal_state():
    """Each test starts with a portal that has been told nothing."""
    STORED.clear()
    ADHOC.clear()
    CERTIFY.update(title="Certification — Fixture",
                   heading="Certify and submit")
    NAMES.update(user_field="username", pass_field="password",
                 code_field="code", code_label="One-time code",
                 code_heading="Enter your one-time code")
    yield
    STORED.clear()


@pytest.fixture(scope="session")
def portal() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()


# What the stand-in model "infers". Keyed by the label a person would read,
# which is exactly what the real prompt shows it.
async def drive(run, answers: dict | None = None, *, stop_at: str | None = None,
                rounds: int = 14, timeout: float = 40.0):
    """Run a filing to the end, answering whatever it stops for.

    `answer_gate` used to do this: a callable the run consulted inline. With
    `interrupt` the filing *returns* when it needs a person and is started
    again with their answer, so a test drives it in a loop instead.

    `answers` maps what it asked for to what to say; anything not listed gets
    the first option offered, or a plausible code. `stop_at` leaves the filing
    parked on that ask, for a test that wants to look at it.
    """
    answers = answers or {}
    task = run.launch()
    for _ in range(rounds):
        async with asyncio.timeout(timeout):
            await task
        if run.asked is None:
            return run
        ask = run.asked.get("ask")
        if ask == stop_at or ask == "signature":
            # Nobody answers a signature. The filing rests there until the
            # person signs on the agency's own page, so driving stops too.
            return run
        offered = run.asked.get("options") or []
        value = answers.get(ask, offered[0] if offered else "447126")
        await run.answer(value)
        task = run._task
    raise AssertionError(f"still going after {rounds} answers: {run.asked}")


def inbox_gate(portal: str):
    """An answerer that reads the mock's stand-in inbox. Caller-side, always.

    This is what an unattended run is: somebody who knows where their own test
    mailbox is. It used to live in the filing loop, which meant the agent could
    open a tab and collect a code that had been sent to *them*, so a test
    affordance counted as permission and they never saw their own code.

    Nothing on the server knows this exists.
    """
    async def answer(handoff) -> str:
        if handoff.options:
            return handoff.options[0]
        text = await asyncio.to_thread(
            lambda: urlopen(portal + "/inbox", timeout=5).read().decode())
        found = re.search(r"code is (\d{6})", text)
        return found.group(1) if found else ""
    return answer


def write_profile(root: Path, name: str, *,
                  logins: dict[str, str] | None = None,
                  state: str | None = None) -> Path:
    """A copy of the real citizen record, with its `logins` replaced.

    Tests need handles for the *fixture* agencies, and the real record should
    not carry test entries. `logins` and `state` are the two things a test
    varies. A second citizen with their own login is the whole point of the
    credentials being per-person.
    """
    record = yaml.safe_load((ROOT / "profile" / "maria.yaml").read_text())
    record["logins"] = logins or {}
    if state is not None:
        record["identity"]["mailing_state"] = state
    path = root / "profile" / f"{name}.yaml"
    path.write_text(yaml.safe_dump(record, sort_keys=False))
    return path


@pytest.fixture
def root(tmp_path, portal, monkeypatch) -> Path:
    """A project root whose catalogue points at the fixture portal.

    Two entries, both in a made-up state so they cannot collide with the real
    catalogue: one where the agent may read the code from a test inbox, and one
    where the code goes to their phone and they must be asked. That second entry is
    the real-world case, and a bug once let a test inbox override it.
    """
    (tmp_path / "profile").mkdir()
    # Connected to `fixture` and not to `fixture_other`, which is what makes
    # "they have not connected that agency" testable.
    write_profile(tmp_path, "maria", logins={"fixture": "maria/fixture",
                                             "fixture_slow": "maria/fixture"})

    # Their record says CA; the fixture entries say ZZ, so a test must ask for
    # them by id and can never accidentally resolve to the real portal.
    (tmp_path / "filings.yaml").write_text(f"""
- id: fixture
  what: Fixture unemployment claim
  when: job_loss
  state: ZZ
  agency: Fixture Portal
  ready: yes
  website: {portal}/
  agent: edd_ca
  # Nothing here about codes or inboxes. The agent asks a person for anything
  # it cannot read off the page, and who answers is the caller's business
  # see `inbox_gate`, which is what an unattended caller looks like.
  #
  # Comfortable on purpose. This bounds *every* stop now, not just the
  # signature, so a filing that parks for a code and is answered a moment
  # later must not be given up on. A test that wants the clock to run out
  # passes `session_seconds=` instead. The real entry says 600.
  session_lasts_seconds: 30

- id: fixture_slow
  what: Fixture claim whose session lasts long enough to look at
  when: job_loss
  state: ZZ
  agency: Fixture Portal (unhurried)
  ready: yes
  website: {portal}/
  agent: edd_ca
  # Long enough for a test to fetch a frame of the live page. `fixture` keeps
  # three seconds so a test that wants the watch to *expire* does not wait.
  session_lasts_seconds: 30

- id: fixture_other
  what: Fixture claim with a second agency
  when: job_loss
  state: ZZ
  agency: Second Fixture Portal
  ready: yes
  website: {portal}/
  agent: edd_ca
  session_lasts_seconds: 3
""")
    monkeypatch.setenv("CIVARA_LOGIN_MARIA_FIXTURE_USERNAME", "claimant1")
    monkeypatch.setenv("CIVARA_LOGIN_MARIA_FIXTURE_PASSWORD", "Passw0rd!")
    return tmp_path


class ScriptedSessions(Sessions):
    """Real Stagehand and a real Chromium, with the model answered locally.

    The only thing this changes about production is where the model calls go:
    `scripted_model` answers them from the accessibility tree Stagehand put in
    the prompt, so the suite needs no API key and no network. The page, the
    locators, the selector resolution, the variable substitution and the
    actions are all the real ones, which the previous double replaced with
    Playwright's, and that gap is where four live bugs hid behind a green run.
    """

    def model_for(self, record):
        return scripted_model()


@pytest_asyncio.fixture
async def sessions():
    pool = ScriptedSessions()
    yield pool
    await pool.shutdown()


@pytest_asyncio.fixture
async def show(page, portal):
    """Put some HTML in front of the veto on a real page.

    Stagehand's page has no `set_content`, which is Playwright's, so an
    ad-hoc page has to be served rather than injected. Which is closer to what
    a portal does anyway: the document arrives over HTTP, with a real URL.
    """
    async def put(html: str):
        path = f"/adhoc-{uuid.uuid4().hex[:8]}"
        ADHOC[path] = html.encode()
        await page.goto(portal + path)
        return page

    return put


@pytest_asyncio.fixture
async def page(sessions):
    """A blank page on a real browser, for things that only need a DOM."""
    session = await sessions.open({"id": "blank", "website": "about:blank"})
    yield session.page
    await sessions.close(session)


@pytest_asyncio.fixture
async def service(sessions, root, tmp_path):
    """Reads its fixtures from `root` and writes its screenshots to tmp.

    Both are required arguments, so a test cannot accidentally reach into the
    repository. The suite used to write 23 screenshots into `.civara/` per run
    because `artifacts` had a default.
    """
    from langgraph.checkpoint.memory import InMemorySaver

    from services.filing.service import FilingService

    # In memory rather than sqlite: the tests do not restart a process, they
    # just need somewhere for a paused filing to live between answers.
    made = FilingService(sessions, root=root, artifacts=tmp_path / "artifacts",
                         checkpointer=InMemorySaver())
    yield made

    # A test that leaves a filing mid-flight leaves a task holding a page, and
    # the next test then waits on a browser being torn down underneath it.
    # Three review tests passed alone and hung together for exactly this.
    # A test that starts a filing and returns, which several do on purpose
    # leaves it running. Cancel it and give it a moment, but never wait on it:
    # a task blocked inside a browser call may not notice being cancelled, and
    # teardown hanging for a minute is worse than a browser closed under it.
    for run in made.list():
        for task in (getattr(run, "_task", None),
                     getattr(run, "_watching", None),
                     getattr(run, "_expiry", None)):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(task, 2.0)
