# Civara design decisions

A government benefits portal is a hard thing to automate, for reasons that have
nothing to do with how clever the automation is.

* The pages change without warning, and nobody tells you. There is no API and
  no versioning and no test accounts.
* Filing a claim is not one page. It is sign in, a code texted to a phone, some
  forms, a summary, and a declaration made under penalty of perjury.
* Parts of it are not ours to do. Only the claimant can read the code on their
  own phone, and only the claimant can sign.

Two obvious approaches each fail, and they fail in opposite directions.

**Write it as a script.** Plain Playwright with hardcoded selectors is exact
and fast right up until the portal changes, and then it does the wrong thing
confidently. We had eight such strings once, and every one of them worked on
exactly one website.

**Let a model drive.** Tools like browser-use hand an agent the goal and the
browser and let it work out each next action for itself. It reads the page,
picks a move, does it, looks again. This model is not deterministic and burns
lot of tokens as well on every step without having a repeatable steps. 

The difference is not how clever the model is. It is who owns the loop. If the
agent owns it, then "never sign anything" is an instruction in a prompt, and
instructions in prompts are advice. If our code owns it, "never sign anything"
is a branch the model has no way to route around, and the same rule holds on a
page nobody has seen before.

**Buy the whole thing.** Skyvern is a platform rather than a library: you give
it a site and a goal and it runs the filing for you. We tried it, and as of
September 2026 it was not steady enough to put a benefits claim
through. That is a note about one month's experience with a young product.

The reason not to revisit it on stability alone is the same one as above.
Handing the whole job to a platform hands over the loop, and with it the answer
to what happens on the certification page. Even a rock-solid version of that
shape would leave the one rule we cannot compromise living in somebody else's
control flow.

So the work is split between two pieces, and the split is the design.

### Stagehand decides what to touch on a page

Stagehand is asked a question in words, such as "the username field, the
password field, and the button that signs in", and answers with the elements it
found. Our code then decides whether to touch any of them.

* Nothing in the codebase hardcodes a selector. A portal that renames its boxes
  costs nothing, which is the whole reason for paying a model to read a page.
* The claimant's values never reach the model. Stagehand is given the *names*
  of the fields, answers with `%placeholder%`, and puts the real values in
  inside the browser. What goes to a model provider is the shape of the page
  and a list of variable names, never an SSN or a password.
* Every suggestion it makes is refused unless our own rules allow it. Stagehand
  proposes; `safety.py` disposes. It has proposed a honeypot on the first run
  we ever did, and it has read a captcha word off an image and offered to type
  it. Both were refused.

### LangGraph decides where the filing goes

The journey is written as a graph of steps rather than a loop, and the graph
belongs to one agency.

* The route is fixed in code, so the model cannot invent a step, skip the
  review, or wander to another page. It reads sign in, wait for the code, fill
  the claim, check the answers, hand over to be signed.
* A filing stops for a person without anything waiting around. `interrupt()`
  parks the graph where it stands and the answer, arriving over HTTP minutes
  later, resumes it from that line. There is no polling and no background task
  holding a question.
* Each agency writes its own graph. New York EDD may sign in late, ask for
  documents first, or have no certification page at all, and none of that
  touches California.

That last point is why the safety rules do not live in the graph. If the graph
owned them, a second agency's graph could leave them out. They live in the
steps every graph is built from, so an agency cannot skip a rule by forgetting
to write it down.

### How the two fit

    LangGraph    which step comes next, and where a filing pauses for a person
    Stagehand    which element on this page, and what may be typed into it

### Design decisions

* Using the langgraph for each agent, we can provide a repeatable and durable graph of steps for each
  agent. This will help us to maintain the steps for each agent and also provide a better control on the
  flow of the filing process.
* Stagehand provides a browser automation layer that can read and interact with web pages. It 
  has the option to cache to be able repeat the same steps for another user without burning 
  tokens. When the page has changed, then Stagehand detects that it varies from cache and burns 
  tokens to read the page again.
* Currently, we are not maintaining this cache or versioning it. For our real production, we 
  will need to maintain a cache and also versioning of it and Stagehand cloud can provide some 
  these features. We are not using Stagehand cloud for now, but we should consider it for the future.
* We are also not using the Stagehand cloud, so we don't have the streaming feature and wrote 
  our live.py to stream the data to our UI. This can be avoided with hosted solution.
* Using browser-use, we burn tokens on every filing since it will not be caching, Stagehand provides
  the cost benefit once we have the caching ability with the hosted option. Rough estimation was $3
  per filing with browser-use.
* Our llm.py is a wrapper on the llm provider, and it is the only place we call a model. It is also 
  the only place we scrub the prompt and the answer to remove any sensitive information. We are also 
  using a litellm provider to make use of the routing features. This gives us a better control on the 
  data that goes to and from the model provider. Stagehand cloud also provides the data redaction to 
  avoid sensitive data being sent to LLM but it doesn't control on the screenshots with SSN visible 
  pages. So we are using our own llm.py to have better control on the sensitive data.
* `agent/base.py` provides the base class for all the agents, so we can implement other agents in 
   the future. It also provides the base steps and safety rules, recording that all the agents will 
  use.
* `service/filing.py` provides the filing service, which is the main entry point for the filing process. It also 
  provides the event handling and the state management for the filing process. So based on the 
  user's state and county, the service can determine which agent to invoke for the required action.
* `DBOS` is not used in this project, but we can consider for the future if we need a workflow 
  along with the filing graph.
* Currently, we are exposing the prometheus metrics for the application. But for the LLM evals, 
  tracing and other metrics we can consider using the required tools like Stagehand cloud, 
  LangSmith / Arize but that is not implemented in this project.
* Currently, the filing run is in process for the demo but for the production this will not work 
  or scale.
* Our the Captcha the model is not handling it even though it can read the captcha and type it.
  Since the new model of captchas used by some the agencies are not readable by the model unless 
  they are in the SVG format. So we are asking the user to solve it and then continue the filing 
  process just like the OTP.
* Even for the attestation, since it is not legal that a bot can sign the attestation, we are asking 
  the user to sign it and then continue the filing process.
* Any time the model is not able to determine any value for the form, it will prompt the user to 
  answer that question by providing him the values from that page.
* For the demo, I am sending the api key with some money loaded on it so you can run locally to test
  it.
* The screenshots are saved to the .civara folder for now but these needs to be captured along with 
  the VNC session in production. That is the advantage with Stagehand as browser-use only provides
  the screenshots but not live session that the user can watch if required.

## Where things live

    agent/                     everything that touches a browser
      agents/                  one file per agency. The only place a new one goes.
        edd_ca.py              California's journey, as a graph
      kit/                     what every agency is built from
        journey/               base.py, steps.py, safety.py
        browser/               session.py, capture.py, patience.py
        record/                secrets.py, credentials.py
        llm.py                 every model call, scrubbed
      registry.py              which file in agents/ files with which agency

    services/                  the work, and nothing about how it was asked for
      catalog.py               what can be filed, where, and whether we can yet
      filing/                  run.py, service.py, events.py
      live/                    the real agency page, and watching for a signature

    api/                       transport only

## Metrics

`GET /metrics`, Prometheus text, outside `/api/v1` on purpose. It is not part
of the API a citizen's browser talks to, it is not versioned with it, and a
monitoring system should not have to follow our versioning to find it.

    civara_filings_total{status,agency}     how a filing ended
    civara_filing_seconds{agency}           how long it took, end to end
    civara_parked_seconds{ask}              how long people took, by what we asked
    civara_pages_total{kind}                form / summary / declaration
    civara_model_calls_total{operation}     observe / act
    civara_model_tokens_total{direction}    in / out
    civara_model_seconds                    how long a model took
    civara_refusals_total{reason}           what we would not act on