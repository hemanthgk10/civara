/* Civara — the two screens, driven by a real filing.
 *
 * The service emits numbered events; this folds them into the view state the
 * mockup was designed around. It invents nothing: every step shown is a page
 * the agent actually reached, and every value shown is one it actually typed.
 *
 * The steps list grows as pages are observed rather than showing a known
 * 8-step plan, because the agent genuinely does not know the portal's shape in
 * advance. Stagehand caches what it has already seen of a page; we do not
 * keep a script of our own to replay.
 * Showing a confident plan we do not have would be the one lie this screen
 * cannot afford.
 */
(function (global) {
  "use strict";

  var GLYPH = { done: "✓", now: "●", stop: "!", wait: "○" };

  /* Where this demo's stand-in inbox lives.
   *
   * It is here, in the demo's own screen, because it is a fact about our mock
   * and not about any agency. It used to travel the other way -- written in
   * filings.yaml, read by the service, sent out in the gate event -- which
   * meant the catalogue described our test harness and the agent could see a
   * mailbox it had no business knowing existed. Set it to null and the link
   * simply does not appear. */
  var DEMO_INBOX = "https://mockportal.onrender.com/inbox/claimant1";
  var KINDS = ["start", "step", "fill", "note", "gate", "answered",
               "readback", "watching", "submitted", "expired", "error", "done"];

  // One place, so a version bump is one edit rather than eight.
  var API = "/api/v1";

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function clock(unix) {
    var d = new Date((unix || Date.now() / 1000) * 1000);
    return d.toTimeString().slice(0, 8);
  }

  async function post(url, body) {
    var res = await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body || {})
    });
    var payload = await res.json().catch(function () { return {}; });
    if (!res.ok) {
      var detail = payload.detail || {};
      // FastAPI answers its own validation failures with `detail` as a *list*,
      // not the object our handlers send, so reaching for `.message` found
      // nothing and the person was shown "Unprocessable Entity".
      if (Array.isArray(detail)) {
        detail = { message: (detail[0] && detail[0].msg) || res.statusText };
      }
      var err = new Error(detail.message || detail.error || res.statusText);
      // A refused answer leaves the filing where it was. A 500 does not.
      err.answerable = res.status === 409 || res.status === 422;
      throw err;
    }
    return payload;
  }

  /* Start a filing. Returns {id, status}.
   *
   * Note what is *not* sent: which agency. The browser used to name the portal,
   * which made it responsible for a decision it has no business making. It
   * sends the life event; the server works out the agency from the state on their
   * own record. */
  function start(when) {
    return post(API + "/runs", { when: when || "job_loss" });
  }

  function answer(runId, value) {
    return post(API + "/runs/" + encodeURIComponent(runId) + "/answer",
                { value: value });
  }


  function relay(runId, body) {
    return post(API + "/runs/" + encodeURIComponent(runId) + "/input", body);
  }

  /* ------------------------------------------------------------- rendering */

  function renderSide(s) {
    var total = s.steps.length;
    var rows = s.steps.map(function (step, i) {
      var last = i === total - 1;
      var kind = "done";
      if (last) {
        if (s.gate) kind = "stop";
        else if (s.status === "running" || s.status === "pending") kind = "now";
        else if (s.status === "failed") kind = "stop";
      }
      return '<div class="step ' + kind + '"><span class="g">' + GLYPH[kind] +
             "</span><span>" + esc(step) + "</span></div>";
    }).join("");

    var foot = total
      ? (s.status === "done" ? total + " steps completed"
                             : "step " + total + " so far")
      : "waiting for the portal";
    return "<h2>Steps</h2>" + rows + '<div class="foot">' + foot + "</div>";
  }

  function renderLog(s) {
    if (!s.log.length) return "";
    var rows = s.log.slice(-14).map(function (row) {
      return '<div class="row"><span class="tm">' + esc(row.at) +
             '</span><span class="msg">' + esc(row.message) + "</span></div>";
    }).join("");
    return '<div class="log">' + rows + "</div>";
  }

  function renderGate(s) {
    var g = s.gate;
    var body = "";

    // The live page, when there is one. It is what they *read* -- the word a
    // captcha is asking for is printed on it and nowhere else. On a terminal
    // stop it is also where they act, because signing is theirs. On any other
    // stop it is not: the filing is parked on an `interrupt` and only an
    // answer sent back resumes it, so typing into the page would leave them
    // watching a form they had already filled in going nowhere. Which is
    // exactly what happened when this branch replaced the answer box instead
    // of sitting above it.
    var live = g.showsPage && !s.expired
      ? '<div class="live"><p class="livenote">' +
        (g.terminal
          ? "This is the agency\u2019s own certification page, live, in the " +
            "session we already signed you into. Read it, tick their box, " +
            "type your name and submit it \u2014 click and type here exactly " +
            "as you would on their site. We won\u2019t do it for you."
          : "This is the agency\u2019s own page, live, so you can read what it " +
            "is asking for. Type your answer in the box underneath it \u2014 " +
            "that is what carries the filing on.") +
        "</p><div class=\"port\">" +
        '<img id="screen" alt="The portal\u2019s page, live" ' +
        'tabindex="0"></div></div>'
      : "";

    if (g.terminal) {
      // A link cannot work here: the authenticated session lives in a browser
      // on the server and no cookie can cross to theirs, so a link is a login
      // wall plus a fresh one-time code. The real page is brought to them and
      // their clicks relayed to it. They sign; the agent is a pipe.
      body = s.expired
        ? "<p>We stopped holding your session open. Nothing was submitted — " +
          "sign in to the portal and your answers will still be there.</p>"
        : live;
    } else if (g.options && g.options.length) {
      body = live + '<div class="acts">' + g.options.map(function (o) {
        return '<button class="btn" type="button" data-answer="' + esc(o) +
               '">' + esc(o) + "</button>";
      }).join("") + "</div>";
    } else {
      // A one-time code is six digits. Anything else is a word or a phrase
      // the page is asking for -- a captcha word, a job title -- and a
      // numeric box capped at eight characters could not hold it, so the
      // answer could not be typed even once the page was on screen.
      var code = g.kind === "otp";
      body = live + '<div class="acts"><input class="answer" id="gate-input" ' +
             (code ? 'autocomplete="one-time-code" inputmode="numeric" ' +
                     'maxlength="8" placeholder="000000" '
                   : 'autocomplete="off" maxlength="120" ' +
                     'placeholder="type what the page is asking for" ') +
             'aria-label="' + esc(g.prompt) + '">' +
             '<button class="btn go" type="button" data-act="send">' +
             "Send</button></div>" +
             // A mock portal has no phone to text. Rather than reading the code
             // for them, say plainly where the stand-in one can be found.
             // The agent never visits it; they do.
             (g.demoInbox
               ? '<p class="livenote" style="margin-top:12px">Demo only: this ' +
                 "portal can\u2019t text a real phone \u2014 " +
                 '<a class="link" href="' + esc(g.demoInbox) + '" ' +
                 'target="_blank" rel="noopener">see the code it sent</a>.</p>'
               : "");
    }

    var refused = s.rejected
      ? '<p class="livenote" role="alert" style="margin-bottom:12px">' +
        esc(s.rejected) + " Nothing has been submitted \u2014 try again.</p>"
      : "";

    var why = g.kind === "review"
      ? "<p>This is everything we put on your claim. Check it before it goes " +
        "any further — we won't take it to the signature until you say it's " +
        "right.</p>"
      : g.kind === "field" && g.options && g.options.length
      ? "<p>Your own words don't match any option the agency accepts, and this " +
        "choice is legally consequential — so we've stopped rather than guess. " +
        "Pick the one that fits.</p>"
      : g.kind === "field"
      ? "<p>The form is asking for something we don't hold, and we won't make " +
        "an answer up. " +
        (g.showsPage
          ? "<strong>It's printed on the page below</strong> — read it off " +
            "there and type it into the box under it.</p>"
          : "Tell us what it should say and we'll put it in.</p>")
      : g.kind === "signature"
        ? "<p>California requires the claimant to certify this under penalty " +
          "of perjury. That signature is yours alone — we filled in everything " +
          "up to it.</p><p><strong>Nothing has been submitted.</strong> This is " +
          "what the portal holds right now:</p>"
        : "<p>We can't read your messages, so this part is yours.</p>";

    var reassure = g.terminal
      ? "We'll keep this here. Nothing is submitted until you sign it yourself."
      : g.kind === "review"
        ? "Nothing has been submitted. Say the word and we'll take it to the "
          + "signature — which only you can give."
        : g.kind === "field"
          ? (g.showsPage
              ? "We'll hold your place. The page below is the agency's own, " +
                "live -- read from it, and answer in the box."
              : "We'll hold your place while you find it.")
          : "We'll hold your place — nothing is lost while you look for it.";

    return '<div class="card stop"><div class="flag">' +
           '<span class="tag stop">Needs you</span></div>' +
           "<h3>" + esc(g.prompt) + "</h3>" + refused + why +
           (g.terminal || g.kind === "review" ? renderReadback(s) : "") +
           body +
           '<div class="reassure">' + reassure + "</div></div>";
  }

  function renderReadback(s) {
    var keys = Object.keys(s.readback || {});
    if (!keys.length) return "";
    return '<div class="log">' + keys.map(function (k) {
      return '<div class="row"><span class="tm">' + esc(k) +
             '</span><span class="msg">' + esc(s.readback[k]) + "</span></div>";
    }).join("") + "</div>";
  }


  function renderPanel(s) {
    if (s.submitted) {
      return '<div class="card good"><div class="flag">' +
             '<span class="tag good">Filed</span></div>' +
             "<h3>Your claim is filed</h3>" +
             (s.submitted.confirmation
               ? '<p>Keep this number. The agency will ask for it every time ' +
                 'you contact them about this claim.</p>' +
                 '<div class="conf">' + esc(s.submitted.confirmation) + "</div>"
               : "<p>" + esc(s.submitted.detail || "The agency recorded your " +
                 "claim but did not give a confirmation number.") + "</p>") +
             renderReadback(s) + "</div>" + renderLog(s);
    }

    if (s.stoppedAt === "correction") {
      return '<div class="card bad"><div class="flag">' +
             '<span class="tag bad">Stopped</span></div>' +
             "<h3>You said something looks wrong</h3>" +
             "<p><strong>Nothing was submitted.</strong> Your answers are still " +
             "on the portal, unsigned — nothing you told us is lost.</p>" +
             "<p>Someone at Civara is looking at what we got wrong. We'll text " +
             "you when it's ready for you again.</p>" +
             renderReadback(s) + "</div>" + renderLog(s);
    }

    if (s.gate) return renderGate(s) + renderLog(s);

    if (s.status === "failed") {
      return '<div class="card bad"><div class="flag">' +
             '<span class="tag bad">Stopped</span></div>' +
             "<h3>This isn't what we expected</h3>" +
             "<p>" + esc(s.error || "The filing stopped.") + "</p>" +
             "<p><strong>Everything you've entered is saved. Nothing was " +
             "submitted.</strong></p>" +
             // No promises we cannot keep. Nobody is watching this and
             // nothing sends a text, so saying otherwise leaves somebody
             // waiting for a message that will never arrive.
             "<p>Nothing further happens on its own. Your answers are still " +
             "on the agency's own site, so you can sign in there and carry " +
             "on from where this stopped.</p></div>" +
             renderLog(s);
    }

    if (s.status === "done" || s.status === "needs_human") {
      return '<div class="card good"><div class="flag">' +
             '<span class="tag good">Filled in</span></div>' +
             "<h3>Your claim is filled in and waiting for you</h3>" +
             "<p>Here is exactly what the portal has. Nothing has been " +
             "submitted.</p>" + renderReadback(s) + "</div>" + renderLog(s);
    }

    var now = s.now
      ? '<div class="now"><div class="spin"></div><div>' +
        '<div class="t">' + esc(s.now.title) + "</div>" +
        (s.now.value ? '<div class="v">' + esc(s.now.value) + "</div>" : "") +
        '<div class="prov">from your profile</div></div></div>'
      : '<div class="now"><div class="spin"></div><div class="t">' +
        esc(s.steps.length ? s.steps[s.steps.length - 1] : "Opening the portal") +
        "</div></div>";
    return now + renderLog(s);
  }

  /* ---------------------------------------------------------------- driving */

  function live(runId, els) {
    var s = {
      status: "pending", steps: [], log: [], now: null,
      gate: null, error: null, readback: {}, portal: null,
      watching: false, expired: false, submitted: null, stoppedAt: null,
    };

    function paint() {
      if (els.meta) {
        els.meta.textContent =
          s.status === "running" ? "filing now" :
          s.status === "needs_human" ? "paused — waiting for you" :
          s.status === "failed" ? "paused — nothing was submitted" :
          s.submitted ? "filed" :
          s.status === "done" ? "finished — nothing submitted" : "starting…";
      }
      els.side.innerHTML = renderSide(s);
      els.panel.innerHTML = renderPanel(s);
      // Widen the page while they sign, but keep the steps rail: they should
      // never lose track of where they are in their own claim.
      var signing = !!(s.gate && (s.gate.terminal || s.gate.kind === "field"))
                    && !s.expired;
      document.body.classList.toggle("signing", signing);
      wire();
    }

    function send(value) {
      // Kept, not cleared. If the server refuses the value -- not one of the
      // answers offered, or nothing is waiting -- the filing is still parked
      // and still answerable, which is exactly why it refused rather than
      // acting. Clearing the gate and calling the whole filing failed left
      // the red "someone at Civara is looking at it" card and no way back
      // short of a reload.
      var parked = s.gate;
      s.gate = null;
      s.rejected = null;
      paint();
      answer(runId, value).catch(function (err) {
        if (err.answerable) {
          s.gate = parked;
          s.rejected = err.message;
        } else {
          s.error = err.message;
          s.status = "failed";
        }
        paint();
      });
    }

    function wire() {
      els.panel.querySelectorAll("[data-answer]").forEach(function (b) {
        b.onclick = function () { send(b.getAttribute("data-answer")); };
      });

      wireScreen();

      var send_ = els.panel.querySelector('[data-act="send"]');
      var input = els.panel.querySelector("#gate-input");
      if (send_ && input) {
        input.focus();
        send_.onclick = function () {
          if (input.value.trim()) send(input.value.trim());
        };
        input.onkeydown = function (e) {
          if (e.key === "Enter" && input.value.trim()) send(input.value.trim());
        };
      }
    }

    // The live signature page: poll frames, relay clicks and keys back.
    var frameTimer = null;
    var lastFrame = null;

    function stopFrames() {
      if (frameTimer) { clearInterval(frameTimer); frameTimer = null; }
    }

    // paint() replaces the panel's markup on every event, so the <img> is a new
    // element each time. Everything here looks the image up when it runs rather
    // than closing over one -- a captured reference goes stale on the next
    // repaint and frames then load into a node that is no longer on the page.
    function refreshFrame() {
      var img = els.panel.querySelector("#screen");
      if (!img) { stopFrames(); return; }
      var next = API + "/runs/" + encodeURIComponent(runId) +
                 "/screen?t=" + Date.now();
      var probe = new Image();
      probe.onload = function () {
        lastFrame = next;
        var live = els.panel.querySelector("#screen");   // may have been replaced
        if (live) live.src = next;
      };
      probe.onerror = function () { stopFrames(); };
      probe.src = next;
    }

    // A gesture that does not reach the page must say so. Swallowing these
    // is how every relayed click failed silently for a while: the
    // certification page arrived as a picture nobody could tick a box on, and
    // the screen said nothing at all.
    function relayFailed(err) {
      var note = els.panel.querySelector(".livenote");
      if (note) {
        note.textContent = "That did not reach the page (" +
          (err && err.message ? err.message : "no reason given") +
          "). Nothing has been submitted.";
      }
    }

    function wireScreen() {
      var img = els.panel.querySelector("#screen");
      if (!img) { stopFrames(); return; }

      // Carry the last frame across a repaint so the card does not flash blank.
      if (!img.src && lastFrame) img.src = lastFrame;

      if (!frameTimer) {
        refreshFrame();
        frameTimer = setInterval(refreshFrame, 900);
      }

      // Map a click on the scaled image back to the page's own coordinates.
      img.onclick = function (event) {
        if (!img.naturalWidth) return;
        var box = img.getBoundingClientRect();
        var scale = img.naturalWidth / box.width;
        relay(runId, {
          action: "click",
          x: (event.clientX - box.left) * scale,
          y: (event.clientY - box.top) * scale
        }).then(refreshFrame).catch(relayFailed);
        img.focus();
      };

      img.onkeydown = function (event) {
        var body = null;
        if (event.key.length === 1) {
          body = { action: "type", text: event.key };
        } else if (["Enter", "Tab", "Backspace", "ArrowDown", "ArrowUp",
                    "ArrowLeft", "ArrowRight", " "].indexOf(event.key) >= 0) {
          body = { action: "key", key: event.key === " " ? "Space" : event.key };
        }
        if (!body) return;
        event.preventDefault();
        relay(runId, body).then(refreshFrame).catch(relayFailed);
      };

      img.onwheel = function (event) {
        event.preventDefault();
        relay(runId, { action: "scroll", dy: event.deltaY })
          .then(refreshFrame).catch(relayFailed);
      };
    }

    var source = new EventSource(API + "/runs/" + encodeURIComponent(runId) +
                                "/events");

    KINDS.forEach(function (kind) {
      source.addEventListener(kind, function (message) {
        var e = JSON.parse(message.data);
        var d = e.data || {};

        if (kind === "start") { s.status = "running"; s.portal = d.portal; }
        else if (kind === "step") { s.steps.push(e.message); s.now = null;
                                    if (d.url) s.url = d.url; }
        else if (kind === "fill") {
          // The title only. This used to split the message on " = " to pull a
          // value out and show it, but nothing emits that shape, so the value
          // was always null and the provenance line rendered bare. Worth
          // removing rather than leaving: the moment anything did emit it, an
          // unredacted value from the claimant's record would reach the
          // browser down a path with no masking on it.
          s.now = { title: e.message, value: null };
        } else if (kind === "gate") {
          // A terminal gate happens on a page the loop never emitted a `step`
          // for, so add it -- otherwise the sidebar flags the previous page as
          // the place we stopped, which is not where we are.
          if (d.terminal && d.heading &&
              s.steps[s.steps.length - 1] !== d.heading) {
            s.steps.push(d.heading);
          }
          s.gate = { kind: d.kind, prompt: e.message,
                     options: d.options || [], terminal: !!d.terminal,
                     showsPage: !!d.shows_page,
                     demoInbox: d.kind === "otp" ? DEMO_INBOX : null };
          s.status = "needs_human";
        } else if (kind === "answered") {
          s.gate = null;
          s.status = "running";
          // A new review round starts from a clean slate.
        }
        else if (kind === "readback") { s.readback = d; }
        else if (kind === "watching") { s.watching = true; }
        else if (kind === "expired") { s.watching = false; s.expired = true; }
        else if (kind === "submitted") {
          s.submitted = d; s.watching = false; s.gate = null;
          s.status = "done";
          stopFrames();
        }
        else if (kind === "error") { s.error = d.detail || e.message;
                                     s.status = "failed"; }
        else if (kind === "done") { s.status = d.status || "done";
                                    s.stoppedAt = d.stopped_at;
                                    s.watching = false;
                                    source.close(); }

        if (kind !== "start") {
          s.log.push({ at: clock(e.at), message: e.message });
        }
        paint();
        // Lets the page keep a conversation going alongside the work surface.
        if (els.onEvent) { try { els.onEvent(kind, e, s); } catch (err) {} }
      });
    });

    source.onerror = function () {
      // EventSource reconnects by itself and replays via Last-Event-ID, so a
      // dropped connection is not something to alarm them about.
      if (source.readyState === EventSource.CLOSED && s.status === "running") {
        s.status = "failed";
        s.error = "Lost the connection to the filing.";
        paint();
      }
    };

    paint();
    return { close: function () { stopFrames(); source.close(); } };
  }

  global.Civara = { start: start, answer: answer,
                    live: live };
})(window);
