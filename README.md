# Civara

An agent that files an unemployment claim on a government portal for somebody,
and stops for them at every point only they can answer: the code texted to
their phone, a question the record has no answer for, and the signature.

**The claimant always signs.** No code path in this project submits an
attestation.

Why it is built this way is in [design.md](design.md). This file is only how to
run it.

## What you need

* Python 3.14, installed for you by `make setup`
* [uv](https://docs.astral.sh/uv/) for dependencies
* An Anthropic API key, or any other provider LiteLLM can reach
* A Chromium, installed for you by `make setup`

## Setting up

```sh
make setup          # python, dependencies, a chromium, and a .env to fill in
```

Then open `.env` and fill in two things:

```sh
ANTHROPIC_API_KEY=sk-ant-...

# The claimant's login for one agency. The variable name comes from the handle
# on their record: profile/maria.yaml says `ca-unemployment: maria/ca-unemployment`,
# which upper-cases into the name below. A second claimant is a different
# variable, never a shared one.
CIVARA_LOGIN_MARIA_CA_UNEMPLOYMENT_USERNAME=claimant1
CIVARA_LOGIN_MARIA_CA_UNEMPLOYMENT_PASSWORD=Passw0rd!
```
Currently, this provided so you don't have to look for one.

## Running it

```sh
make serve          # then open http://127.0.0.1:8000
```

Say yes on the notification screen and the filing starts. It signs in, gets
past the one-time code, fills the claim, reads the answers back to you, and
stops at the certification page with the agency's own page live on screen for
you to sign.

```yaml
website: http://127.0.0.1:8000/
```

The service reads `filings.yaml` once at startup, so restart it after changing
that.

## Checks

```sh
make check          # lint, types and the offline suite. What CI would run.
make test           # the offline suite on its own
make coverage       # the same, with an HTML report in htmlcov/
```

## Where things are

| | |
|---|---|
| `http://127.0.0.1:8000/` | the screen a claimant watches |
| `http://127.0.0.1:8000/filing?run=<id>` | one filing on its own, to rejoin by id |
| `http://127.0.0.1:8000/docs` | the API, with somewhere to try it |
| `http://127.0.0.1:8000/openapi.json` | the same as a schema |
| `http://127.0.0.1:8000/metrics` | Prometheus, deliberately outside `/api/v1` |
| `http://127.0.0.1:8000/healthz` | liveness |

### The API

Everything is under `/api/v1`.

| | |
|---|---|
| `POST /runs` | start a filing. Returns at once; it runs for minutes. |
| `GET /runs` | every filing this process knows about |
| `GET /runs/{id}` | one filing: where it is, what it stopped for, what it stored |
| `POST /runs/{id}/answer` | answer what it stopped for |
| `GET /runs/{id}/events` | watch it happen, as server-sent events |
| `GET /runs/{id}/screen` | the agency's live page, while it waits for a signature |
| `POST /runs/{id}/input` | relay one click or keystroke to that page |

`POST /runs` takes the life event, not the agency. Which agency follows from
that and the state on the claimant's record, so a browser never picks one.

## Logs

One JSON line per event on stdout, shaped so a collector picks it up without
being configured. Every line from one filing carries the same `run_id`.

```sh
make serve 2>&1 | jq -c 'select(.run_id) | {level,msg,run_id}'
```

```json
{"level":"info","msg":"filing started","run_id":"b3b745c5"}
{"level":"info","msg":"waiting for the claimant","run_id":"b3b745c5"}
```

## Layout

```
src/agent/       everything that touches a browser
  agents/        one file per agency. The only place a new one goes.
  kit/           what every agency is built from
src/services/    the work, and nothing about how it was asked for
src/api/         transport only
web/             the screens
profile/         the claimant's record
filings.yaml     which agencies can be filed with, and where
```

`make clean` removes the caches and the saved screenshots.
