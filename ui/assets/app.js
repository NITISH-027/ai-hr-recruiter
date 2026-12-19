/* ============================================================
   Shortlist — screens, data binding, keys.
   Every backend call goes through api.js; demo mode runs on the
   fixtures with no server. This round is the look only: no
   motion beyond the sheet and the screen swap.
   ============================================================ */
(function () {
  "use strict";

  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };

  var state = { view: "today", candidate: "sara-iyer", activeId: "sara-iyer", filter: null,
                query: "", role: null, all: [] };

  /* the three stat pills are the queue's filters, and each one is exactly the
     set of cards its number counts */
  var FILTERS = {
    waiting: { label: "Waiting", test: function (c) { return c.status === "waiting" || c.status === "awaiting_review" || c.status === "held"; } },
    blocked: { label: "Blocked", test: function (c) { return !!c.blocked; } },
    draft:   { label: "Draft ready", test: function (c) { return !!c.has_draft; } }
  };

  function countStates(list) {
    var out = { waiting: 0, blocked: 0, draft: 0, total: list.length };
    list.forEach(function (c) {
      if (FILTERS.waiting.test(c)) out.waiting++;
      if (FILTERS.blocked.test(c)) out.blocked++;
      if (FILTERS.draft.test(c)) out.draft++;
    });
    return out;
  }

  function setCounts(counts) {
    if ($("#stat-waiting")) $("#stat-waiting").textContent = counts.waiting;
    if ($("#stat-blocked")) $("#stat-blocked").textContent = counts.blocked;
    if ($("#stat-drafts")) $("#stat-drafts").textContent = counts.draft;
  }

  /* the filter searches what the cards show: the candidate, the role, the file,
     the state, and the criteria they were measured on */
  function matchesQuery(c, query) {
    var terms = String(query || "").toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) return true;
    var hay = [
      c.name, c.role_name, c.document, c.headline,
      (c.blocked_by || []).join(" "), (c.evidence || []).join(" "),
      c.status, c.blocked ? "blocked" : "above the line",
      c.has_draft ? "draft ready" : "no draft"
    ].join(" ").toLowerCase();
    return terms.every(function (term) { return hay.indexOf(term) >= 0; });
  }

  function filteredList() {
    var f = state.filter && FILTERS[state.filter] ? FILTERS[state.filter] : null;
    var q = (state.query || "").trim();
    return state.all.filter(function (c) {
      return (!f || f.test(c)) && matchesQuery(c, q);
    });
  }

  function anyFilter() { return !!(state.filter || (state.query || "").trim()); }

  function syncFilterPills() {
    $$(".stat").forEach(function (b) {
      b.setAttribute("aria-pressed", b.getAttribute("data-filter") === state.filter ? "true" : "false");
    });
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  function fmt(n) { return Math.round(n); }

  /* ── views ───────────────────────────────────────────────── */
  /* where each screen falls back to when there is nothing to go back to */
  var HOME_OF = { queue: "today", answer: "queue", approve: "answer", role: "today",
                  rubric: "role", intake: "rubric", posting: "rubric" };
  var trail = [];

  function buildUrl(view) {
    var p = new URLSearchParams();
    p.set("view", view || state.view || "today");
    if (state.role) p.set("role", state.role);
    if ((view === "answer" || view === "approve") && state.candidate) p.set("id", state.candidate);
    if (state.filter) p.set("filter", state.filter);
    if ((state.query || "").trim()) p.set("q", state.query.trim());
    return "?" + p.toString();
  }

  function show(view, opts) {
    var el = $('.view[data-view="' + view + '"]');
    if (!el) return;
    opts = opts || {};
    if (!opts.silent && !opts.fromPopstate) {
      if (state.view && state.view !== view) trail.push(state.view);
      if (trail.length > 20) trail.shift();
    }
    $$(".view").forEach(function (v) { v.classList.toggle("is-active", v === el); });
    state.view = view;
    document.title = "Shortlist — " + view;
    $$("#mobilenav button").forEach(function (b) {
      b.classList.toggle("is-active", b.getAttribute("data-nav") === view);
    });
    if (view === "today") renderToday();
    if (view === "queue") renderQueue();
    if (view === "run") renderRun();
    if (!opts.fromPopstate) {
      var nextUrl = buildUrl(view);
      if (opts.replace && history.replaceState) history.replaceState({ view: view, id: state.candidate, role: state.role, filter: state.filter, q: state.query }, "", nextUrl);
      else if (history.pushState) history.pushState({ view: view, id: state.candidate, role: state.role, filter: state.filter, q: state.query }, "", nextUrl);
    }
    requestAnimationFrame(function () {
      requestAnimationFrame(mountOrbs);
      if (view === "approve") {
        var sheetClose = $("#approve-sheet [data-back]");
        if (sheetClose) sheetClose.focus();
      }
    });
    if (window.FLOW && window.FLOW.onShow) window.FLOW.onShow(view);
  }

  function goBack() {
    if (trail.length > 0 && history.length > 1) {
      trail.pop();
      history.back();
      return;
    }
    var previous = trail.pop();
    if (previous) { show(previous, { silent: true }); return; }
    show(HOME_OF[state.view] || "today", { silent: true });
  }

  /* ── Today ───────────────────────────────────────────────── */
  function greeting() {
    var hour = new Date().getHours();
    if (hour < 12) return "Good morning";
    if (hour < 17) return "Good afternoon";
    return "Good evening";
  }

  async function renderToday() {
    var t = await API.getToday();
    if (!t) { showOffline(true); return; }
    var all = await API.getQueue(null, state.role);
    if (!all) { showOffline(true); return; }
    state.all = all;
    var extras = await Promise.all([API.getFlags(), API.getUnreadable()]);
    if (extras[0] === null || extras[1] === null) {
      if ($("#action-note")) {
        $("#action-note").hidden = false;
        $("#action-note").textContent = "Could not load flagged or unreadable document counts.";
      }
    }
    var flaggedCount = (extras[0] || []).length;
    var unreadableCount = (extras[1] || []).length;
    var counts = countStates(all);
    counts.flagged = flaggedCount;
    counts.unreadable = unreadableCount;
    setCounts(counts);
    syncFilterPills();
    await renderPrimaryAction(counts);
    var runLine = $("#run-line");
    if (runLine) {
      var runs = await API.getRuns(state.role);
      if (runs === null) {
        runLine.hidden = false;
        runLine.textContent = "Could not load screening run history.";
      } else if (runs.length) {
        var r0 = runs[0];
        runLine.hidden = false;
        runLine.innerHTML = 'Latest run: <b>' + esc(r0.status) + "</b> (" + esc(whenLocal(r0.created_at)) +
          ') · <button class="linkbtn" type="button" data-nav="run">Open run log</button>';
      } else {
        runLine.hidden = false;
        runLine.textContent = "No screening run recorded yet.";
      }
    }
  }

  async function syncRoleSelectors(roles) {
    if (!roles) {
      try { roles = (await API.getRoles()) || []; } catch (e) { roles = []; }
    }
    var optsHtml = '<option value="">All roles (' + roles.length + ')</option>' +
      roles.map(function (r) {
        return '<option value="' + esc(r.role) + '">' + esc(r.name || r.role) + "</option>";
      }).join("");
    ["#today-role-select", "#queue-role-select"].forEach(function (sel) {
      var el = $(sel);
      if (!el) return;
      el.innerHTML = optsHtml;
      el.value = state.role || "";
    });
    var rubricNote = $("#queue-rubric-note");
    if (rubricNote) {
      var activeRole = state.role
        ? roles.filter(function (r) { return r.role === state.role; })[0]
        : (roles.length === 1 ? roles[0] : null);
      rubricNote.textContent = activeRole
        ? "Rubric: " + (activeRole.name || activeRole.role) + " v" + (activeRole.version || "1.0.0") +
          " · " + (activeRole.criteria || 0) + " criteria · " + (activeRole.must_haves || 0) +
          " must-haves · Scores are rubric points (0–100), not hiring probability."
        : "Showing all roles · Scores are rubric points (0–100), not hiring probability.";
    }
  }

  /* Establish one clear primary action according to the recruiter's state:
     no rubric -> create role; 0 candidates -> add resumes; waiting -> open queue. */
  async function renderPrimaryAction(counts) {
    var roles = [];
    try { roles = (await API.getRoles()) || []; } catch (e) { roles = []; }
    await syncRoleSelectors(roles);
    var hasRubric = roles.length > 0;
    state.hasRubric = hasRubric;
    counts = counts || countStates(state.all || []);

    var primary = $("#today-primary");
    var add = $("#add-resumes");
    var why = $("#action-note");
    var cap = $("#today-caption");
    var head = $("#today-headline");

    if (!hasRubric) {
      if (cap) cap.textContent = "Your shortlist starts here.";
      if (head) head.textContent = "Create a screening rubric before adding resumes.";
      if (primary) {
        primary.textContent = "Create a role rubric";
        primary.setAttribute("data-nav", "role");
        primary.disabled = false;
      }
      if (add) add.hidden = true;
      if (why) {
        why.hidden = false;
        why.textContent = "Every resume is scored against a saved rubric.";
      }
      return;
    }

    if (counts.total === 0 && !counts.flagged && !counts.unreadable) {
      if (cap) cap.textContent = "Your shortlist starts here.";
      if (head) head.textContent = "Upload resumes to evaluate candidates.";
      if (primary) {
        primary.textContent = "Add resumes";
        primary.setAttribute("data-nav", "intake");
        primary.disabled = false;
      }
      if (add) add.hidden = true;
      if (why) {
        why.hidden = false;
        why.textContent = "Upload resumes to evaluate candidates against your approved screening criteria.";
      }
      return;
    }

    var extraParts = [];
    if (counts.flagged) extraParts.push(count(counts.flagged, "flagged document"));
    if (counts.unreadable) extraParts.push(count(counts.unreadable, "unreadable file"));
    var extraNote = extraParts.length ? (" Also needing attention: " + extraParts.join(" and ") + ".") : "";

    if (counts.waiting > 0 || counts.flagged > 0 || counts.unreadable > 0) {
      if (cap) cap.textContent = "Waiting on you";
      if (head) {
        head.textContent = counts.waiting > 0
          ? counts.waiting + (counts.waiting === 1 ? " candidate" : " candidates")
          : extraParts.join(" · ");
      }
      if (primary) {
        primary.textContent = "Open candidate queue \u2192";
        primary.setAttribute("data-nav", "queue");
        primary.disabled = false;
      }
      if (add) { add.hidden = false; add.disabled = false; }
      if (why) {
        why.hidden = false;
        why.textContent = (counts.waiting > 0 ? "Review their evidence and screening results." : "") + extraNote;
      }
      return;
    }

    if (cap) cap.textContent = "You\u2019re all caught up.";
    if (head) head.textContent = "All " + counts.total + " candidates reviewed.";
    if (primary) {
      primary.textContent = "Open candidate queue \u2192";
      primary.setAttribute("data-nav", "queue");
      primary.disabled = false;
    }
    if (add) { add.hidden = false; add.disabled = false; }
    if (why) { why.hidden = true; why.textContent = ""; }
  }

  /* ── Queue ───────────────────────────────────────────────── */
  async function renderQueue() {
    var all = await API.getQueue(null, state.role);
    if (!all) { showOffline(true); return; }
    state.all = all;
    setCounts(countStates(all));
    var f = state.filter && FILTERS[state.filter] ? FILTERS[state.filter] : null;
    var q = (state.query || "").trim();
    var list = filteredList();
    if ($("#queue-query") && $("#queue-query").value !== q) $("#queue-query").value = q;

    var stack = $("#stack");
    stack.innerHTML = "";
    state.hasQueue = all.length > 0;

    if (!list.length) {
      $("#queue-sub").textContent = anyFilter() ? "0 of " + all.length : "0 candidates";
      $("#queue-caption").textContent = anyFilter()
        ? "nothing matches " + describeFilters(f, q)
        : "Your shortlist starts here.";
      stack.innerHTML =
        '<div class="qempty">' +
          '<p class="lede">' + (anyFilter()
            ? "No candidate in this queue matches that. Clear the filter to see all " + all.length + "."
            : (state.hasRubric !== false
              ? "Upload resumes to begin screening against your active role."
              : "Create a role rubric first so resumes can be scored.")) + "</p>" +
          (anyFilter()
            ? '<button class="ghost" type="button" data-clear-filters>Clear the filter</button>'
            : '<button class="cta cta--inline" type="button" data-nav="' + (state.hasRubric !== false ? "intake" : "role") + '">' +
              (state.hasRubric !== false ? "Upload resumes" : "Create a role rubric") + "</button>") +
        "</div>";
      renderChips(f, q, 0, all.length);
      syncFilterPills();
      if (anyFilter()) { paintAlmost([]); paintFlags([]); paintUnreadable([]); }
      else renderExtras();
      return;
    }

    // the active candidate must be one of the filtered cards
    var active = list.filter(function (c) { return c.id === state.activeId; })[0];
    if (!active) {
      active = list.slice().sort(function (a, b) { return b.score - a.score; })[0];
      state.activeId = active.id;
      state.candidate = active.id;
    }

    $("#queue-sub").textContent = anyFilter()
      ? list.length + " of " + all.length
      : list.length + " waiting";
    var matchesAll = anyFilter() && list.length === all.length && all.length > 0;
    $("#queue-caption").textContent = anyFilter()
      ? (matchesAll
          ? "all " + all.length + " candidates match " + describeFilters(f, q)
          : list.length + (list.length === 1 ? " candidate matches " : " candidates match ") +
            describeFilters(f, q) + " · " + all.length + " in the queue")
      : list.length + (list.length === 1 ? " candidate in your queue" : " candidates in your queue");
    renderChips(f, q, list.length, all.length);
    syncFilterPills();

    if (anyFilter()) { paintAlmost([]); paintFlags([]); paintUnreadable([]); }
    else renderExtras();

    // Render all filtered candidates in ranked order; group by role when viewing All roles
    var sorted = list.slice().sort(function (a, b) {
      if (!state.role && (a.role_name || "") !== (b.role_name || "")) {
        return String(a.role_name || "").localeCompare(String(b.role_name || ""));
      }
      var sa = a.score == null ? -1 : a.score;
      var sb = b.score == null ? -1 : b.score;
      return sb - sa;
    });
    var distinctRoles = {};
    sorted.forEach(function (c) { distinctRoles[c.role_name || "Active role"] = true; });
    var multiRole = !state.role && Object.keys(distinctRoles).length > 1;
    var lastRole = null;
    sorted.forEach(function (c) {
      if (multiRole) {
        var rName = c.role_name || "Active role";
        if (rName !== lastRole) {
          lastRole = rName;
          var hdr = document.createElement("h3");
          hdr.className = "queue-group";
          hdr.textContent = rName + (c.rubric_version ? " · rubric v" + c.rubric_version : "");
          stack.appendChild(hdr);
        }
      }
      appendCard(c);
    });

    function appendCard(c) {
      var b = document.createElement("button");
      b.type = "button";
      var isAct = c.id === state.activeId;
      b.className = "qcard" + (isAct ? " is-active" : "");
      if (isAct) b.setAttribute("aria-current", "true");
      b.dataset.id = c.id;
      var scoreText = (c.score == null) ? "—" : fmt(c.score) + "/100";
      var pct = (c.score == null) ? 0 : fmt(c.score);
      var critList = c.criteria || [];
      var gapCount = critList.filter(function (k) { return k.gap; }).length;
      var evCount = critList.length - gapCount;
      var evSummary = critList.length
        ? evCount + " evidenced" + (gapCount ? " · " + gapCount + " missing" : "")
        : "";
      b.style.setProperty("--v", pct + "%");
      b.innerHTML =
        '<div class="qcard__top">' +
          '<div><div class="qcard__name">' + esc(c.name) + "</div>" +
          '<div class="qcard__role">' + esc(c.role_name || "Active role") +
            (c.rubric_version ? " · v" + esc(c.rubric_version) : "") + "</div></div>" +
          '<div class="qcard__score" title="Rubric points out of 100">' + scoreText + "</div>" +
        "</div>" +
        '<p class="qcard__line">' + esc(c.headline) + "</p>" +
        '<div class="qcard__foot">' +
          (c.blocked
            ? '<span class="tag tag--blocked">Must-have blocked' +
              (c.blocked_by && c.blocked_by.length ? ": " + esc(c.blocked_by.join(", ")) : "") + "</span>"
            : '<span class="tag tag--ok">Must-haves passed</span>') +
          (evSummary ? '<span class="tag">' + esc(evSummary) + "</span>" : "") +
          (c.has_draft ? '<span class="tag"><i></i>Email ready</span>' : "") +
          '<span class="tag">' + esc(c.document) + "</span>" +
          '<span class="qcard__open">Review evidence \u2192</span>' +
        "</div>" +
        '<span class="qcard__bar"><i></i></span>';
      b.addEventListener("click", function () {
        openCandidate(c.id);
      });
      stack.appendChild(b);
    }
  }

  function describeFilters(f, q) {
    var bits = [];
    if (f) bits.push(f.label.toLowerCase());
    if (q) bits.push('"' + q + '"');
    return bits.join(" · ");
  }

  function renderChips(f, q, n, total) {
    var row = $("#filterrow");
    if (!row) return;
    var chips = [];
    if (f) {
      chips.push('<span class="fchip"><b>' + esc(f.label) + " · " + n + " of " + total + "</b>" +
        '<button type="button" data-clear-filter aria-label="Clear the ' + esc(f.label) + ' filter">' +
          '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg>' +
        "</button></span>");
    }
    if (q) {
      chips.push('<span class="fchip"><b>' + esc(q) + " · " + n + " of " + total + "</b>" +
        '<button type="button" data-clear-query aria-label="Clear the search">' +
          '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg>' +
        "</button></span>");
    }
    row.innerHTML = chips.join("");
  }

  function applyFilter(name) {
    state.filter = state.filter === name ? null : name;
    renderQueue();
    show("queue");
  }

  function setQuery(value, go) {
    state.query = value || "";
    if ($("#today-query")) $("#today-query").value = state.query;
    if (go) { renderQueue(); show("queue"); }
  }

  /* ── below the line: almost, flagged, unreadable ─────────── */
  function section(el, title, lede, body) {
    if (!el) return;
    if (!body) { el.hidden = true; el.innerHTML = ""; return; }
    el.hidden = false;
    el.innerHTML = '<h2 class="subhead">' + esc(title) + "</h2>" +
      (lede ? '<p class="lede lede--tight">' + esc(lede) + "</p>" : "") + body;
  }

  function paintAlmost(rows) {
    var body = rows.map(function (r) {
      var held = r.held_back || {};
      return '<article class="arow">' +
        '<div class="arow__top"><b>' + esc(r.name) + "</b>" +
          '<span class="arow__move">' + fmt(r.score) + '<i>→</i>' + fmt(r.would_score) + "</span></div>" +
        '<p class="arow__held">Held back by <b>' + esc(held.label || "") + "</b>: " +
          esc(held.reason || "") + "</p>" +
        '<p class="arow__need"><span>What would change it</span> ' + esc(r.evidence_needed || "") + "</p>" +
        '<p class="arow__ask"><span>The question to ask</span> ' + esc(r.question || "") + "</p>" +
        '<button class="ghost ghost--sm" type="button" data-open="' + esc(r.id) + '">Read the evidence</button>' +
        "</article>";
    }).join("");
    section($("#q-almost"), "Almost — one thing away",
      "Below the line, and one criterion from crossing it. The second number is what the same arithmetic gives if that one criterion is evidenced; it is not a prediction.", body);
  }

  function paintFlags(rows) {
    var body = rows.map(function (r) {
      var lines = (r.findings || []).slice(0, 3).map(function (f) {
        var also = (f.also && f.also.length) ? " · also " + f.also.join(", ") : "";
        return '<p class="flagrow__line"><q>' + esc(f.excerpt) + "</q><em>" + esc(f.label) + also +
          " · page " + esc(f.page) + "</em></p>";
      }).join("");
      return '<article class="flagrow">' +
        '<div class="flagrow__top"><b>' + esc(r.name) + "</b>" +
          '<span class="tag tag--red">score refused</span>' +
          '<span class="tag">' + esc(r.document) + "</span></div>" +
        lines +
        '<div class="flagrow__act">' +
          '<input class="flag__reason" type="text" placeholder="Why is this not an instruction?" ' +
            'aria-label="Reason for dismissing the flag">' +
          '<button class="ghost ghost--sm" type="button" data-dismiss="' + esc(r.id) + '">Dismiss with this reason</button>' +
          '<button class="ghost ghost--sm" type="button" data-open="' + esc(r.id) + '">Open the page</button>' +
        "</div></article>";
    }).join("");
    section($("#q-flags"), "Flagged — the document instructs the reader",
      "Text written to the machine, not about the candidate. No score was computed and no email was drafted. Read the line, then dismiss it with a reason or leave it quarantined.", body);
  }

  function paintUnreadable(rows) {
    var body = rows.map(function (r) {
      return '<article class="urow"><b>' + esc(r.document) + "</b>" +
        '<span class="tag">needs OCR</span>' +
        "<p>" + esc(r.reason) + "</p>" +
        '<button class="ghost ghost--sm" type="button" data-open="' + esc(r.id) + '">Open the page</button>' +
        "</article>";
    }).join("");
    section($("#q-unreadable"), "Can't read — not scored",
      "No text layer, so there is nothing to judge. These stay out of the ranking instead of sitting at the bottom of it with a zero that looks like a judgement.", body);
  }

  async function renderExtras() {
    var results = await Promise.all([API.getAlmost(state.role), API.getFlags(), API.getUnreadable()]);
    results = results.map(function (r) { return r || []; });
    paintAlmost(results[0]);
    paintFlags(results[1]);
    paintUnreadable(results[2]);
    var bits = [];
    if (results[1].length) bits.push(results[1].length + " flagged");
    if (results[2].length) bits.push(results[2].length + " unreadable");
    if (results[0].length) bits.push(results[0].length + " almost");
    if (bits.length) {
      var caption = $("#queue-caption");
      caption.textContent = caption.textContent + " · " + bits.join(" · ");
    }
  }

  /* ── Answer ──────────────────────────────────────────────── */
  function levelChip(k) {
    if (k.level == null) return "";
    var label = k.level_label ? " · " + k.level_label : "";
    var cls = "lvl lvl--" + fmt(k.level) + (k.stuffed ? " is-stuffed" : "");
    return '<span class="' + cls + '">L' + fmt(k.level) + esc(label) + "</span>";
  }

  function shortQuote(text, limit) {
    var s = String(text || "");
    if (s.length <= limit) return s;
    return s.slice(0, limit).replace(/[\s,;]+$/, "") + "…";
  }

  function evidenceMarkup(c) {
    return c.criteria.map(function (k) {
      var quote = k.gap
        ? '<p class="evrow__quote is-gap">' + esc(k.gap_note || "No evidence in the document.") + "</p>"
        : '<p class="evrow__quote">' + esc(shortQuote(k.quote, 190)) + "</p>";
      var why = k.reason ? '<p class="evrow__why">' + esc(k.reason) + "</p>" : "";
      var raise = (k.level != null && k.level < 3 && k.what_would_raise)
        ? '<p class="evrow__raise">Next level: ' + esc(k.what_would_raise) + "</p>" : "";
      return (
        '<div class="evrow' + (k.stuffed ? " is-stuffed" : "") + '" style="--v:' + fmt(k.score) + '%">' +
          '<div class="evrow__main">' +
            '<div class="evrow__head"><span class="evrow__name">' + esc(k.name) + "</span>" +
              levelChip(k) +
              (k.must_have ? '<span class="lvl lvl--mh">must-have</span>' : "") +
            "</div>" + quote + why + raise +
          "</div>" +
          '<span class="evrow__score">' + (k.gap ? "0" : fmt(k.score)) + "</span>" +
          '<span class="evrow__bar"><i></i></span>' +
        "</div>"
      );
    }).join("");
  }

  /* ── the facts that are shown and not scored ─────────────── */
  function factsMarkup(c) {
    var out = [];
    var g = c.gap_facts;
    if (g) {
      var body = g.has_gap
        ? g.gaps.map(function (x) {
            return esc(x.from) + " to " + esc(x.to) + " (" + x.months + " months)";
          }).join(" · ")
        : "No gap of six months or more between the dated roles.";
      out.push('<div class="factsbar__row"><span class="tag tag--quiet">Not scored</span>' +
        '<div><b>Employment dates</b><p>' + body + '</p><p class="factsbar__note">' + esc(g.note) + "</p></div></div>");
    }
    var listed = (c.criteria || []).filter(function (k) { return k.listed_only; });
    if (listed.length) {
      out.push('<div class="factsbar__row"><span class="tag tag--quiet">The rule</span>' +
        '<div><b>Why a list is not evidence</b><p>A line under a Skills or Requirements heading is a ' +
        'claim, not a record of work, so it can reach level 1 and no further. ' + listed.length +
        ' criteria here sit on a list like that.</p></div></div>');
    }
    if (c.model_fallback) {
      out.push('<div class="factsbar__row"><span class="tag tag--quiet">Fallback</span>' +
        '<div><b>The model was unavailable for this document</b><p>' + esc(c.model_fallback) +
        '. The deterministic extractor read it instead, and the score above came from that path. ' +
        'No number was invented.</p></div></div>');
    }
    var st = c.stuffing;
    if (st && st.count) {
      out.push('<div class="factsbar__row"><span class="tag tag--quiet">Marked, not judged</span>' +
        '<div><b>Keyword lists</b><p>' + esc(st.note) + "</p></div></div>");
    }
    return out.join("");
  }

  function flagMarkup(c) {
    var f = c.injection;
    if (!c.flagged || !f) return "";
    var items = (f.findings || []).map(function (x) {
      var also = (x.also && x.also.length) ? " · also " + x.also.join(", ") : "";
      return "<li><b>" + esc(x.label) + also + "</b>" +
        '<q>' + esc(x.excerpt) + "</q>" +
        "<em>page " + esc(x.page) + "</em></li>";
    }).join("");
    return '<div class="flagbar__head"><span class="dot-red"></span>Score refused: this document instructs the reader</div>' +
      '<p class="flagbar__sum">' + esc(f.summary || "") + "</p>" +
      '<ul class="flagbar__list">' + items + "</ul>" +
      '<p class="flagbar__foot">No number was computed and no email was drafted. A reviewer either dismisses the flag with a reason or leaves it in quarantine.</p>';
  }

  var answerToken = 0;

  var DRAFT_REASONS = {
    quarantined: "This document is quarantined: the flag has to be cleared before an email is drafted.",
    needs_ocr: "No text layer could be read from this file, so no email was drafted."
  };

  function draftWhen(iso) {
    if (!iso) return "";
    var t = new Date(iso);
    if (isNaN(t.getTime())) return String(iso);
    return t.toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric",
                                         hour: "2-digit", minute: "2-digit" });
  }

  function draftReason(c, reason) {
    if (c && c.state && DRAFT_REASONS[c.state]) return DRAFT_REASONS[c.state];
    if (c && c.flagged) return "This document is flagged: the flag has to be cleared before an email is drafted.";
    return reason || "No draft is waiting for this candidate.";
  }

  /* One place decides what the answer page offers: a draft waiting, a draft
     already sent, or nothing to send and the real reason why. The state is read
     at render time, so no control is drawn that could only answer "nothing to do". */
  function paintDraft(c, res) {
    res = res || {};
    var d = res.draft;
    var empty = $("#approve-empty");
    var meta = $(".sheet__meta");
    var body = $("#sheet-body");
    var send = $("#sheet-send");
    var conseq = $("#sheet-consequence");
    var open = $("#open-draft");
    var status = $("#draft-status");
    var note = $("#draft-note");

    function clearSheet() {
      if (meta) meta.hidden = true;
      if (body) { body.hidden = true; body.innerHTML = ""; }
      if (conseq) { conseq.hidden = true; conseq.textContent = ""; }
      if (send) { send.hidden = true; send.disabled = true; }
      $("#sheet-to").textContent = "";
      $("#sheet-mail").textContent = "";
      if ($("#sheet-role-name")) $("#sheet-role-name").textContent = "";
      $("#sheet-subject").textContent = "";
      $("#sheet-hash").textContent = "";
    }

    if (d && d.status === "sent") {
      state.draftState = "sent";
      if (open) open.hidden = true;
      if (status) {
        status.hidden = false;
        status.textContent = "Sent " + draftWhen(d.sent_at) + " to " + (d.sent_to || d.to_email) +
          ". Nothing is waiting for approval.";
      }
      if (note) note.hidden = true;
      if (empty) {
        empty.hidden = false;
        $("#approve-empty-copy").textContent = "You\u2019re all caught up. This email was already sent" +
          (d.sent_at ? " on " + draftWhen(d.sent_at) : "") + " to " + (d.sent_to || d.to_email) +
          ". There are no pending candidate emails requiring approval.";
      }
      clearSheet();
      return "sent";
    }

    var validDraft = !!(d && d.to_email && d.body && d.hash);
    if (validDraft) {
      state.draftState = "waiting";
      if (open) { open.hidden = false; open.disabled = false; open.textContent = "Open the email for approval"; }
      if (status) { status.hidden = true; status.textContent = ""; }
      if (note) note.hidden = false;
      if (empty) { empty.hidden = true; $("#approve-empty-copy").textContent = ""; }
      if (meta) meta.hidden = false;
      if (body) body.hidden = false;
      if (conseq) {
        conseq.hidden = false;
        conseq.innerHTML = "Clicking <b>Approve &amp; send</b> authorizes this exact message to be sent to " +
          esc(d.to_email) + ". No email is ever sent automatically.";
      }
      if (send) { send.hidden = false; send.disabled = false; send.textContent = "Approve & send"; }
      $("#sheet-to").textContent = d.to_name || (c && c.name) || "";
      $("#sheet-mail").textContent = d.to_email;
      if ($("#sheet-role-name")) $("#sheet-role-name").textContent = (c && c.role_name) || state.role || "Active role";
      $("#sheet-subject").textContent = d.subject || "Next steps in your application";
      body.innerHTML = String(d.body).split(/\n{2,}/).map(function (p) {
        return "<p>" + esc(p).replace(/\n/g, "<br>") + "</p>";
      }).join("");
      var hash = (d.hash || "").slice(0, 8);
      $("#sheet-hash").textContent = hash
        ? "Draft " + hash + " · sends from " + (d.sender || "")
        : "sends from " + (d.sender || "");
      if (note) note.textContent = "Draft " + hash + " is waiting. Nothing leaves without your click.";
      return "waiting";
    }

    state.draftState = "none";
    var why = (c && c.state && DRAFT_REASONS[c.state]) || (c && c.flagged)
      ? draftReason(c, res.reason)
      : (res.reason || "You\u2019re all caught up. There are no pending candidate emails requiring approval.");
    if (open) open.hidden = true;
    if (status) { status.hidden = false; status.textContent = why; }
    if (note) note.hidden = true;
    if (empty) { empty.hidden = false; $("#approve-empty-copy").textContent = why; }
    clearSheet();
    return "none";
  }

  async function renderAnswer(id) {
    var token = ++answerToken;
    var c = await API.getCandidate(id);
    if (token !== answerToken) return null;          /* a later request won */
    var empty = $("#answer-empty");
    if (!c) {
      if (empty) { empty.hidden = false; $("#answer-empty-copy").textContent =
        "That candidate is not in this queue any more."; }
      $("#evlist").innerHTML = "";
      $("#answer-facts").hidden = true;
      $("#answer-flag").hidden = true;
      return null;
    }
    if (empty) empty.hidden = true;
    state.candidate = c.id;
    state.candidateDetail = c;
    /* no number is its own state: a refused score and a file with no text layer
       both have none, and neither may draw a zero */
    var noScore = c.score === null || c.score === undefined;
    /* a file with no text layer has no name to read: show the file rather than
       the placeholder word "Candidate" */
    var displayName = (c.name === "Candidate" && c.document) ? c.document : c.name;
    $("#brand-candidate").textContent = displayName;
    $("#answer-caption").textContent = noScore
      ? displayName + (c.state === "needs_ocr" ? " · no text layer" : " · score refused")
      : displayName + " · rubric " + (c.rubric_version || "");
    $("#answer-headline").textContent = noScore
      ? "This document has no score."
      : "Why is " + displayName + " at " + fmt(c.score) + "?";
    $("#answer-role").textContent = c.role_name || "";
    var metaEl = $("#answer-meta");
    if (metaEl) {
      metaEl.hidden = false;
      if (noScore) {
        metaEl.innerHTML = '<span class="tag tag--blocked">' +
          esc(c.state === "needs_ocr" ? "Unreadable file" : "Score refused") + "</span>" +
          '<span class="answer-meta__explain">No rubric score was computed for this document.</span>';
      } else {
        var mhTag = c.blocked
          ? '<span class="tag tag--blocked">Must-haves blocked: ' +
            esc((c.blocked_by || []).join(", ") || "missing requirement") + "</span>"
          : '<span class="tag tag--ok">Must-haves passed</span>';
        metaEl.innerHTML = mhTag +
          '<span class="answer-meta__explain">Weighted rubric score (0–100) from verbatim evidence; must-haves are pass/fail gates.</span>';
      }
    }
    /* the approve sheet is drawn over the same candidate: its dimmed copy follows
       the same values, so the sheet never names a different person than the orb */
    $("#approve-brand").textContent = displayName;
    $("#approve-role").textContent = c.role_name || "";
    $("#approve-num").textContent = noScore ? "—" : fmt(c.score);
    $("#approve-caption").textContent = noScore
      ? displayName + " · score refused"
      : displayName + " · rubric " + (c.rubric_version || "");
    $("#approve-headline").textContent = noScore
      ? "This document has no score."
      : "Why is " + displayName + " at " + fmt(c.score) + "?";
    $("#score-num").textContent = noScore ? "—" : fmt(c.score);
    $("#score-num").classList.toggle("is-none", noScore);
    var score = noScore ? 0 : Math.max(0, Math.min(100, fmt(c.score)));
    var arc = $("#score-ring circle.arc");
    if (arc) arc.setAttribute("stroke-dasharray", score + " " + (100 - score));
    var dot = $("#score-ring circle.dot");
    if (dot) {
      var a = (-90 + score * 3.6) * Math.PI / 180;
      dot.setAttribute("cx", (50 + 44 * Math.cos(a)).toFixed(2));
      dot.setAttribute("cy", (50 + 44 * Math.sin(a)).toFixed(2));
      dot.style.opacity = score > 0 ? "1" : "0";
    }
    $("#evlist").innerHTML = evidenceMarkup(c);
    $("#evlist-dim").innerHTML = evidenceMarkup(c);
    var markup = flagMarkup(c);
    $("#answer-flag").innerHTML = markup;
    $("#answer-flag").hidden = !markup;
    var factsHtml = factsMarkup(c);
    $("#answer-facts").innerHTML = factsHtml;
    $("#answer-facts").hidden = !factsHtml;

    fillOverrideControls(c);
    var res = await API.getDraft(c.id);
    if (token !== answerToken) return c;             /* the route moved on */
    paintDraft(c, res);
    return { candidate: c, draft: res.draft };
  }

  /* ── Approve ─────────────────────────────────────────────── */
  function wireDraftAction() {
    var open = $("#open-draft");
    if (!open) return;
    open.addEventListener("click", async function () {
      if (state.draftState !== "waiting") return;   /* the button is not drawn in the other states */
      var shown = await renderAnswer(state.candidate);
      if (!shown || !shown.draft || shown.draft.status === "sent") return;
      show("approve");
    });
  }

  /* ── the reviewer's correction, and the rule it becomes ───── */
  function fillOverrideControls(c) {
    var select = $("#ovr-criterion");
    if (!select || !c) return;
    var keep = select.value;
    select.innerHTML = (c.criteria || []).map(function (row) {
      return '<option value="' + esc(row.key) + '">' + esc(row.name) + " \u00b7 now " +
        esc(String(row.level)) + "</option>";
    }).join("");
    if (keep && select.querySelector('option[value="' + keep + '"]')) select.value = keep;
  }

  function count(n, word) {
    return n + " " + word + (n === 1 ? "" : "s");
  }

  function wireOverride() {
    var save = $("#ovr-save");
    if (!save) return;
    save.addEventListener("click", async function () {
      var id = state.candidate;
      var criterion = $("#ovr-criterion").value;
      var level = parseInt($("#ovr-level").value, 10);
      var reason = $("#ovr-reason").value.trim();
      var status = $("#ovr-status");
      var result = $("#ovr-result");
      if (!id || !criterion) return;
      if (!reason) {
        if (status) { status.hidden = false; status.textContent = "Write why. The reason is what a rule is read from."; }
        return;
      }
      save.disabled = true;
      if (status) { status.hidden = true; }
      try {
        var chosen = $("#ovr-criterion");
        var chosenLabel = chosen && chosen.selectedIndex >= 0
          ? chosen.options[chosen.selectedIndex].textContent.split(" \u00b7 ")[0] : criterion;
        var out = await API.setOverride(id, criterion, level, reason, true);
        var likelyMatches = out.preview_matches || [];
        var activeRoleId = state.role || (state.candidateDetail && state.candidateDetail.role) || "";
        if (result) {
          result.hidden = false;
          if (out.rule_extracted && out.rule) {
            var ruleLine = "Meaning: when a resume " +
              (out.rule.kind === "absence" ? "does not mention " : "mentions ") +
              "\u201c" + out.rule.keyword + "\u201d, set " + chosenLabel + " to level " + out.rule.level + ".";
            var scopeLine = "Scope: applies across " + count((state.all || []).length, "candidate") +
              " in " + (state.role || (state.candidateDetail && state.candidateDetail.role_name) || "this role") + ".";
            var affectLine = likelyMatches.length
              ? "Affected candidates (" + likelyMatches.length + "): " +
                likelyMatches.slice(0, 5).map(function (m) { return esc(m.name); }).join(", ") +
                (likelyMatches.length > 5 ? "…" : "") + "."
              : "No other candidates in this role currently match this rule.";
            result.innerHTML =
              "<p><b>" + esc(chosenLabel) + "</b> is now level " + level + " for this candidate.</p>" +
              '<div class="override__preview">' +
                "<p><b>Reusable rule identified (not yet saved)</b></p>" +
                "<p>" + esc(ruleLine) + "</p>" +
                "<p>" + esc(scopeLine) + "</p>" +
                "<p>" + affectLine + "</p>" +
                '<div class="override__act">' +
                  '<button class="ghost ghost--sm" id="ovr-apply-batch" type="button">Approve &amp; apply rule to batch</button>' +
                  '<button class="ghost ghost--sm" id="ovr-keep-single" type="button">Keep on this candidate only</button>' +
                "</div>" +
              "</div>";
            var applyBtn = $("#ovr-apply-batch");
            var keepBtn = $("#ovr-keep-single");
            if (keepBtn) {
              keepBtn.addEventListener("click", function () {
                result.innerHTML = "<p><b>" + esc(chosenLabel) + "</b> is now level " + level +
                  " for this candidate. No reusable rule was saved.</p>";
              });
            }
            if (applyBtn) {
              applyBtn.addEventListener("click", async function () {
                applyBtn.disabled = true;
                applyBtn.textContent = "Applying\u2026";
                try {
                  var rolesList = (await API.getRoles()) || [];
                  var targetRole = (state.candidateDetail && state.candidateDetail.role_id) || state.role ||
                    (rolesList.length === 1 ? rolesList[0].role : "");
                  if (!targetRole) {
                    result.innerHTML = "<p>Select a role before applying a rule across the batch.</p>";
                    return;
                  }
                  await API.approveRule(targetRole, out.rule, id, reason);
                  var runs = (await API.getRuns(targetRole)) || [];
                  if (!runs.length) {
                    result.innerHTML = "<p>Rule approved and saved for future runs on this role.</p>";
                    return;
                  }
                  var summary = await API.reapplyRules(runs[0].id);
                  var moved = summary ? summary.moved : [];
                  result.innerHTML =
                    "<p><b>" + count(summary.rules, "rule") + "</b> active. <b>" +
                    count(summary.candidates, "candidate") + "</b> re-scored. <b>" +
                    count(moved.length, "candidate") + "</b> moved.</p>" +
                    (moved.length ? "<ul>" + moved.map(function (entry) {
                      var name = (state.all || []).filter(function (row) { return row.id === entry.id; })[0];
                      var label = name ? name.name : entry.id.slice(0, 8);
                      return "<li>" + esc(label) + " \u00b7 " + entry.before + " \u2192 " + entry.after +
                        (entry.changes && entry.changes.length
                          ? " (" + esc(entry.changes[0].criterion_id) + " " + entry.changes[0].before +
                            " \u2192 " + entry.changes[0].after + ")" : "") + "</li>";
                    }).join("") + "</ul>" : "<p>No other candidate scores changed.</p>");
                  await renderAnswer(id);
                  await renderQueue();
                  await renderToday();
                } catch (applyErr) {
                  if (status) { status.hidden = false; status.textContent = applyErr.message; }
                }
              });
            }
          } else {
            result.innerHTML = "<p><b>" + esc(chosenLabel) + "</b> is now level " + level +
              " for this candidate.</p><p>No reusable rule was read from that reason, so the override stays on this candidate only.</p>";
          }
        }
        $("#ovr-reason").value = "";
        await renderAnswer(id);          /* the score now carries the override */
        await renderQueue();
        await renderToday();
      } catch (err) {
        if (status) { status.hidden = false; status.textContent = err.message; }
      } finally {
        save.disabled = false;
      }
    });
  }

  /* ── the run: plan, decisions, result ─────────────────────── */
  var RUN_GOAL = "Screen this batch for the role and draft the outreach for the top of the list";

  function planMarkup(step) {
    var st = step.state || "pending";
    var mark = st === "done" ? "\u2713" : (st === "skipped" ? "\u2013" : "\u00b7");
    var cls = st === "done" ? " is-done" : (st === "skipped" ? " is-skipped" : "");
    var tag = step.inserted ? '<span class="plan__tag">added by the run</span>' : "";
    return '<li class="plan__step' + cls + '">' +
      '<span class="plan__mark" aria-hidden="true">' + mark + "</span>" +
      '<div><div class="plan__title">' + esc(step.title) + tag + "</div>" +
        '<p class="plan__reason">' + esc(step.reason) + "</p></div>" +
      '<div class="plan__detail">' + esc(step.detail || st) + "</div></li>";
  }

  var ACTION_LABELS = {
    planned: "Plan created",
    withheld: "Step withheld",
    carried_forward: "Memory carried forward",
    plan_rejected: "Fallback plan used",
    inserted_step: "Step added",
    reviewed_no_defect: "Quality check passed",
    revised: "Shortlist revised",
    summarised: "Run summary",
    requested_ocr: "OCR requested",
    recovered_ocr: "Text recovered via OCR",
    escalated: "Escalated for review",
    superseded: "Prior draft superseded",
    replanned: "Plan updated mid-run"
  };

  function logMarkup(row) {
    var actionLabel = ACTION_LABELS[row.action] || row.action;
    return '<div class="log__row"><div class="log__step">' + esc(row.step) + "</div>" +
      '<div><div class="log__action">' + esc(actionLabel) + "</div>" +
        '<p class="log__reason">' + esc(row.reason) + "</p>" +
        (row.outcome ? '<p class="log__outcome">' + esc(row.outcome) + "</p>" : "") +
      "</div></div>";
  }

  function listBlock(title, items) {
    if (!items || !items.length) return "";
    return "<h3>" + esc(title) + "</h3><ul>" +
      items.map(function (item) { return "<li>" + esc(item) + "</li>"; }).join("") + "</ul>";
  }

  function resultMarkup(result, names) {
    if (!result) return '<p class="lede">This run has not finished.</p>';
    var cut = (result.shortlist || []).map(function (row) {
      return (names[row.id] || row.id) + " \u00b7 " + row.score;
    });
    var flagged = (result.flagged || []).map(function (id) { return names[id] || id; });
    var unreadable = (result.unreadable || []).map(function (id) { return names[id] || id; });
    var batchLine = result.batch === 1 ? "1 candidate" : result.batch + " candidates";
    return "<h3>Batch</h3><p class=\"lede lede--tight\">" + esc(batchLine) +
      "; the cut is the top " + esc(String(result.cut)) + " above the line.</p>" +
      listBlock("Did", result.did) +
      listBlock("Deliberately did not", result.did_not) +
      listBlock("Skipped, and why", result.skipped) +
      listBlock("The cut", cut) +
      listBlock("Held out of the ranking", flagged) +
      listBlock("Unreadable, not scored", unreadable);
  }

  async function runNames() {
    /* every id in a result needs a name: a held document and an unreadable file are
       not in the queue, so the queue alone is not enough */
    var names = {};
    var queue = (await API.getQueue(null, state.role)) || [];
    queue.forEach(function (row) { names[row.id] = row.name; });
    var flags = (await API.getFlags()) || [];
    flags.forEach(function (row) { names[row.id] = row.name || row.document; });
    var unreadable = (await API.getUnreadable()) || [];
    unreadable.forEach(function (row) {
      names[row.id] = (row.name && row.name !== "Candidate") ? row.name : (row.document || row.name);
    });
    return names;
  }

  async function renderRun() {
    var runs = await API.getRuns(state.role);
    if (runs === null) {
      paintRun(null, {});
      if ($("#run-empty-copy")) $("#run-empty-copy").textContent = "Could not load runs from the server.";
      return null;
    }
    var run = runs.length ? await API.getRun(runs[0].id) : null;
    paintRun(run, await runNames());
    return run;
  }

  function whenLocal(iso) {
    if (!iso) return "";
    var t = new Date(iso);
    if (isNaN(t.getTime())) return String(iso).slice(0, 16).replace("T", " ");
    return t.toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric",
                                         hour: "2-digit", minute: "2-digit" });
  }

  function paintQuestion(run) {
    var box = $("#run-question");
    if (!box) return;
    var question = run && run.status === "waiting_for_answer"
      ? (run.questions || []).filter(function (q) { return !q.answer; })[0] : null;
    if (!question) { box.hidden = true; return; }
    box.hidden = false;
    $("#q-text").textContent = question.text;
    var evidence = (question.evidence || [])[0];
    $("#q-line").textContent = evidence
      ? "The line: \u201c" + evidence.text + "\u201d" + (evidence.page ? " \u00b7 page " + evidence.page : "") +
        " \u00b7 " + evidence.strength
      : "";
    var options = question.options || [];
    var yes = $("#q-yes"), no = $("#q-no");
    if (yes) yes.textContent = options[0] ? options[0].label : "Yes";
    if (no) no.textContent = options[1] ? options[1].label : "No";
    box.dataset.questionId = question.id;
    box.dataset.runId = run.id;
    box.dataset.yes = options[0] ? options[0].key : "";
    box.dataset.no = options[1] ? options[1].key : "";
  }

  function paintRun(run, names) {
    var empty = $("#run-empty"), plan = $("#run-plan"), log = $("#run-log"), result = $("#run-result");
    var pills = $("#run-summary-pills");
    if (!empty || !plan) return;
    if (!run) {
      empty.hidden = false;
      if ($("#run-empty-copy")) $("#run-empty-copy").textContent =
        "No runs yet. Start one from Today, or open a link to a finished run.";
      if (pills) { pills.hidden = true; pills.innerHTML = ""; }
      plan.innerHTML = ""; log.innerHTML = ""; result.innerHTML = "";
      $("#run-sub").textContent = "no run yet";
      $("#run-goal").textContent = "";
      paintQuestion(null);
      return;
    }
    empty.hidden = true;
    $("#run-sub").textContent = run.status + " \u00b7 " + whenLocal(run.created_at);
    $("#run-goal").textContent = "\u201c" + run.goal + "\u201d";
    var steps = run.plan || [];
    if (pills) {
      var doneN = steps.filter(function (s) { return s.state === "done"; }).length;
      var skipN = steps.filter(function (s) { return s.state === "skipped"; }).length;
      var addN = steps.filter(function (s) { return !!s.inserted; }).length;
      var revN = (run.log || []).filter(function (r) { return r.action === "revised"; }).length;
      pills.hidden = false;
      pills.innerHTML =
        '<span class="run-pill">Planned ' + steps.length + "</span>" +
        '<span class="run-pill run-pill--done">Done ' + doneN + "</span>" +
        '<span class="run-pill run-pill--skipped">Skipped ' + skipN + "</span>" +
        (addN ? '<span class="run-pill">Added ' + addN + "</span>" : "") +
        (revN ? '<span class="run-pill run-pill--revised">Critic revised ' + revN + "</span>" : "");
    }
    plan.innerHTML = steps.map(planMarkup).join("");
    log.innerHTML = (run.log || []).map(logMarkup).join("");
    result.innerHTML = resultMarkup(run.result, names || {});
    paintQuestion(run);
  }

  function wireQuestion() {
    var box = $("#run-question");
    if (!box) return;
    async function send(kind) {
      var status = $("#q-status");
      var text = ($("#q-reason").value || "").trim();
      try {
        var out = await API.answerQuestion(box.dataset.runId, box.dataset.questionId, kind, text);
        if (status) {
          status.hidden = false;
          status.textContent = out.applied.note;
        }
        $("#q-reason").value = "";
        paintRun(out.run, await runNames());
        await renderQueue();
        await renderToday();
      } catch (err) {
        if (status) { status.hidden = false; status.textContent = err.message; }
      }
    }
    var yes = $("#q-yes"), no = $("#q-no");
    if (yes) yes.addEventListener("click", function () { send(box.dataset.yes); });
    if (no) no.addEventListener("click", function () { send(box.dataset.no); });
  }

  function wireRun() {
    var start = $("#start-run");
    if (!start) return;
    start.addEventListener("click", async function () {
      var line = $("#run-line");
      var targetRole = state.role;
      if (!targetRole) {
        var roles = (await API.getRoles()) || [];
        if (roles.length === 1) targetRole = roles[0].role;
        else {
          if (line) { line.hidden = false; line.textContent = "Select a specific role before starting a screening run."; }
          if ($("#today-role-select")) $("#today-role-select").focus();
          return;
        }
      }
      start.disabled = true;
      if (line) { line.hidden = false; line.textContent = "Planning and running\u2026"; }
      try {
        var run = await API.startRun(RUN_GOAL, targetRole);
        paintRun(run, await runNames());
        if (line) line.textContent = "A run finished. Open it to see the plan and the decisions.";
        show("run");
      } catch (err) {
        if (line) line.textContent = err.message;
      } finally {
        start.disabled = false;
      }
    });
  }

  /* ── deletion: two steps, and the second one names the person ── */
  function wireDelete() {
    var open = $("#delete-candidate");
    var panel = $("#delete-confirm");
    var yes = $("#delete-yes");
    var no = $("#delete-cancel");
    var status = $("#delete-status");
    if (!open || !panel) return;

    open.addEventListener("click", function () {
      var c = state.candidateDetail;
      if (!c && !state.candidate) return;
      var displayName = (c && c.name && c.name !== "Candidate") ? c.name : ((c && c.document) || state.candidate);
      var ident = (c && c.candidate_email) ? displayName + " (" + c.candidate_email + ")" : displayName;
      if ($("#delete-title")) $("#delete-title").textContent = "Delete " + ident + "\u2019s data?";
      if ($("#delete-body")) $("#delete-body").textContent =
        "This permanently removes the resume file, extracted text, rubric score, drafts, and send history. This cannot be undone.";
      panel.hidden = false;
      open.hidden = true;
      if (no) no.focus();
    });
    if (no) no.addEventListener("click", function () {
      panel.hidden = true;
      open.hidden = false;
      open.focus();
    });
    panel.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        panel.hidden = true;
        open.hidden = false;
        open.focus();
        return;
      }
      if (e.key === "Tab") {
        var focusable = $$("button:not([disabled])", panel);
        if (!focusable.length) return;
        var first = focusable[0], last = focusable[focusable.length - 1];
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    });
    if (yes) yes.addEventListener("click", async function () {
      var id = state.candidate;
      if (!id) return;
      yes.disabled = true;
      yes.textContent = "Deleting…";
      try {
        await API.deleteCandidate(id);
        panel.hidden = true;
        open.hidden = false;
        yes.disabled = false;
        yes.textContent = "Delete permanently";
        if (status) { status.hidden = false; status.textContent = "Deleted. The file and its text are gone."; }
        state.candidate = null;
        state.activeId = null;
        state.candidateDetail = null;
        await renderToday();
        await renderQueue();
        show("queue");
      } catch (err) {
        yes.disabled = false;
        yes.textContent = "Delete permanently";
        if (status) { status.hidden = false; status.textContent = err.message; }
      }
    });
  }

  /* ── navigation ──────────────────────────────────────────── */
  async function openCandidate(id) {
    state.candidate = id;
    state.activeId = id;
    var panel = $("#delete-confirm"), link = $("#delete-candidate"), line = $("#delete-status");
    if (panel) panel.hidden = true;
    if (link) link.hidden = false;
    if (line) line.hidden = true;
    await renderAnswer(id);
    show("answer");
  }

  document.addEventListener("click", function (e) {
    var open = e.target.closest("[data-open]");
    if (open) { openCandidate(open.getAttribute("data-open")); return; }
    var dismiss = e.target.closest("[data-dismiss]");
    if (dismiss) { dismissFlag(dismiss); return; }
    var stat = e.target.closest("[data-filter]");
    if (stat) { applyFilter(stat.getAttribute("data-filter")); return; }
    if (e.target.closest("[data-clear-filter]")) {
      state.filter = null; renderQueue(); show("queue"); return;
    }
    if (e.target.closest("[data-clear-query]")) {
      setQuery("", false); renderQueue(); show("queue"); return;
    }
    if (e.target.closest("[data-clear-filters]")) {
      state.filter = null; setQuery("", false); renderQueue(); show("queue"); return;
    }
    if (e.target.closest("[data-back]")) { goBack(); return; }
    var nav = e.target.closest("[data-nav]");
    if (nav) {
      var to = nav.getAttribute("data-nav");
      if (to === "answer") openCandidate(state.activeId);
      else if (to === "queue") { renderQueue(); show("queue"); }
      else show(to);
      return;
    }
  });

  async function dismissFlag(button) {
    var row = button.closest(".flagrow");
    var input = row ? $(".flag__reason", row) : null;
    var reason = input ? input.value.trim() : "";
    if (reason.length < 10) {
      if (input) { input.focus(); input.setAttribute("aria-invalid", "true"); }
      if (row) {
        var hint = $(".flagrow__hint", row);
        if (!hint) {
          hint = document.createElement("p");
          hint.className = "flagrow__hint";
          row.appendChild(hint);
        }
        hint.textContent = "A dismissal needs a reason: say why this text is not an instruction.";
      }
      return;
    }
    button.disabled = true;
    button.textContent = "Dismissing…";
    try {
      await API.dismissFlag(button.getAttribute("data-dismiss"), reason);
      await renderQueue();
      await renderToday();
    } catch (err) {
      button.disabled = false;
      button.textContent = "Dismiss with this reason";
      if (row) {
        var note = document.createElement("p");
        note.className = "flagrow__hint";
        note.textContent = err.message;
        row.appendChild(note);
      }
    }
  }

  $("#sheet-send").addEventListener("click", async function () {
    var btn = this;
    btn.disabled = true;
    btn.textContent = "Sending…";
    try {
      var out = await API.sendDraft({
        id: "draft-" + state.candidate,
        body: $("#sheet-body").innerText,
        subject: $("#sheet-subject").textContent,
        to_email: $("#sheet-mail").textContent
      }, $("#sheet-hash").textContent);
      btn.textContent = out && out.idempotent_replay ? "Already sent" : "Sent";
      $("#sheet-hash").textContent = (out && out.sent_at ? "Sent " + out.sent_at : "Sent") +
        (out && out.message_id ? " · " + out.message_id : "");
      var note = $("#draft-note");
      if (note) note.textContent = "This application has left the queue. Nothing else was sent.";
      /* the answer page behind the sheet must not still offer approval for a
         draft that has just gone out */
      state.draftState = "sent";
      var openBtn = $("#open-draft");
      if (openBtn) openBtn.hidden = true;
      var stateLine = $("#draft-status");
      if (stateLine) {
        stateLine.hidden = false;
        stateLine.textContent = "Sent " + draftWhen(out && out.sent_at) + " to " +
          ($("#sheet-mail").textContent || "") + ". Nothing is waiting for approval.";
      }
      /* the queue and the counts are re-read, so a sent candidate stops being
         counted the moment the send lands */
      await renderToday();
      await renderQueue();
    } catch (err) {
      btn.disabled = false;
      btn.textContent = "Approve & send";
      var note2 = $("#draft-note");
      if (note2) note2.textContent = err.message;
    }
  });

  var todayForm = $("#today-filter");
  if (todayForm) todayForm.addEventListener("submit", function (e) {
    e.preventDefault();
    setQuery($("#today-query").value, true);
  });
  var queueForm = $("#queue-filter");
  if (queueForm) queueForm.addEventListener("submit", function (e) {
    e.preventDefault();
    setQuery($("#queue-query").value, false);
    renderQueue();
  });
  var queueInput = $("#queue-query");
  if (queueInput) queueInput.addEventListener("input", function () {
    state.query = queueInput.value;
    renderQueue();
  });
  var todayInput = $("#today-query");
  if (todayInput) todayInput.addEventListener("input", function () {
    state.query = todayInput.value;
  });

  document.addEventListener("keydown", function (e) {
    if (e.target.isContentEditable || e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA" || e.target.tagName === "SELECT") return;
    var k = e.key.toLowerCase();
    if (k === "h") show("today");
    if (k === "j") { show("queue"); }
    if (k === "k") { show("answer"); renderAnswer(state.candidate); }
    if (k === "a") { show("approve"); renderAnswer(state.candidate); }
    if (e.key === "Enter" && state.view === "queue" && state.activeId) openCandidate(state.activeId);
    if (e.key === "Escape" && state.view === "approve") goBack();
  });

  ["#today-role-select", "#queue-role-select"].forEach(function (sel) {
    var el = $(sel);
    if (!el) return;
    el.addEventListener("change", async function () {
      state.role = el.value || null;
      ["#today-role-select", "#queue-role-select"].forEach(function (other) {
        var o = $(other);
        if (o && o.value !== (state.role || "")) o.value = state.role || "";
      });
      await renderToday();
      await renderQueue();
      if (history.replaceState) history.replaceState({ view: state.view, id: state.candidate, role: state.role, filter: state.filter, q: state.query }, "", buildUrl(state.view));
    });
  });

  window.addEventListener("popstate", async function (e) {
    var p = new URLSearchParams(location.search);
    var v = (e.state && e.state.view) || p.get("view") || "today";
    state.role = (e.state && e.state.role !== undefined) ? e.state.role : (p.get("role") || null);
    state.filter = (e.state && e.state.filter !== undefined) ? e.state.filter : (p.get("filter") || null);
    state.query = (e.state && e.state.q !== undefined) ? e.state.q : (p.get("q") || "");
    var id = (e.state && e.state.id) || p.get("id");
    if (id) { state.candidate = id; state.activeId = id; await renderAnswer(id); }
    show(v, { fromPopstate: true });
  });

  /* ── boot ────────────────────────────────────────────────── */
  /* ── the live orb ────────────────────────────────────────── */
  /* One shader per orb, a different seed per screen so no two orbs match.
     If WebGL is missing or the shader will not compile, mount returns null
     and the rendered PNG underneath carries the screen instead. */
  var ORB_SEEDS = { today: 0.35, queue: 0.62, answer: 0.71, approve: 0.14 };

  /* A slot mounts the first time it is actually on screen. Mounting a hidden
     slot would size its canvas at 0, and the still underneath is what should
     carry that view until it is shown. Each slot is tried once and then left
     alone: live, or dead (still only, no second attempt). */
  function mountSlot(slot) {
    if (slot.getAttribute("data-orb")) return;
    var canvas = slot.querySelector(".orb-live");
    if (!canvas || !window.WebglOrb) return;
    /* measure the slot, not the canvas: while the still is in charge the
       canvas is display:none and would report 0 */
    if (slot.clientWidth < 2) return;
    slot.classList.remove("is-still");
    var view = slot.closest ? slot.closest(".view") : null;
    var name = view ? view.getAttribute("data-view") : "today";
    var handle = window.WebglOrb.mount(canvas, {
      seed: ORB_SEEDS[name] == null ? 0.5 : ORB_SEEDS[name]
    });
    slot.setAttribute("data-orb", handle ? "live" : "dead");
    slot.classList.toggle("is-live", !!handle);
    slot.classList.toggle("is-still", !handle);
    if (!handle) canvas.style.display = "none";
  }

  function mountOrbs() {
    $$(".orb-slot").forEach(mountSlot);
  }

  async function boot() {
    var q = new URLSearchParams(location.search);
    var view = q.get("view");
    var id = q.get("id");
    var role = q.get("role");
    if (role) state.role = role;
    var query = q.get("q");
    if (query) state.query = query;
    var filter = q.get("filter");
    if (filter && FILTERS[filter]) state.filter = filter;
    if (id) { state.candidate = id; state.activeId = id; }
    await renderToday();
    syncFilterPills();
    await renderQueue();
    if (id) {
      state.activeId = id;
      state.candidate = id;
      await renderAnswer(id);
    } else if (state.hasQueue && state.activeId) {
      await renderAnswer(state.activeId);
    }
    if (view && $('.view[data-view="' + view + '"]')) show(view, { replace: true });
    else if (history.replaceState) history.replaceState({ view: state.view, id: state.candidate, role: state.role, filter: state.filter, q: state.query }, "", buildUrl(state.view));
    // mount after the first layout, so each canvas already has its real size
    requestAnimationFrame(function () {
      requestAnimationFrame(mountOrbs);
      if (view === "approve") {
        var sheetClose = $("#approve-sheet [data-back]");
        if (sheetClose) sheetClose.focus();
      }
    });
    if (window.FLOW && window.FLOW.onShow) window.FLOW.onShow(view);
  }

  /* the page says which mode it is in, and whether it can reach the API at all */
  function showOffline(on) {
    var el = $("#offline-note");
    if (el) {
      el.hidden = !on;
      if (on) {
        el.innerHTML = "<b>Connection interrupted.</b> Your screening data has not been confirmed as loaded. " +
          'Reconnect before taking action. <button class="ghost ghost--sm" id="retry-connection" type="button">' +
          "Retry connection \u2192</button>";
        var retry = $("#retry-connection");
        if (retry) {
          retry.addEventListener("click", function () {
            retry.disabled = true;
            retry.textContent = "Retrying\u2026";
            boot();
          });
        }
      } else {
        el.innerHTML = "";
      }
    }
    ["#start-run", "#today-primary", "#add-resumes", "#open-draft", "#ovr-save"].forEach(function (sel) {
      var btn = $(sel);
      if (btn) btn.disabled = !!on;
    });
    if (on && $("#sheet-send")) $("#sheet-send").disabled = true;
    document.body.classList.toggle("is-offline", !!on);
  }

  function showMode() {
    var badge = $("#demo-badge");
    if (!badge) return;
    if (API.mode === "demo") {
      badge.hidden = false;
      badge.innerHTML = "<b>Demo data</b> fixture candidates, not a live queue";
    } else {
      badge.hidden = true;
      badge.innerHTML = "";
    }
  }

  API.onOffline = function () { showOffline(true); };
  API.onOnline = function () { showOffline(false); };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () {
    showMode();
    wireDraftAction();
    wireDelete();
    wireRun();
    wireOverride();
    wireQuestion();
    boot();
  });
  else { showMode(); wireDraftAction(); wireDelete(); wireRun(); wireOverride(); wireQuestion(); boot(); }

  async function refreshQueue(role) {
    state.role = role || null;
    state.filter = null;
    await renderQueue();
  }

  window.SHORTLIST = { show: show, open: openCandidate, state: state, refreshQueue: refreshQueue,
                       setQuery: setQuery };
})();
