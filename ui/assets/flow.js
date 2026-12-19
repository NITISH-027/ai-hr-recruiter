/* ============================================================
   flow.js — the hiring flow the recruiter actually walks.

   Role (paste a JD) → Rubric (read and edit the criteria, save)
   → Resumes (drop a batch, watch each one land) → Shortlist (the
   four approved screens, unchanged) → Posting (the additional
   feature).

   Every value on these screens comes from the server. There are
   no fixtures here: with no server the screens say so and stop.
   ============================================================ */
(function () {
  "use strict";

  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  var STEPS = [["role", "Role"], ["rubric", "Rubric"], ["intake", "Resumes"], ["queue", "Shortlist"]];

  var state = {
    jd: "",
    proposal: null,   // {rubric, facts, source, model_id, warnings}
    role: null,       // {role, version, name}
    posting: null,
    job: null,
    files: [],
    poll: null,
    busy: false
  };

  var EXAMPLE_JD = [
    "Senior Backend Engineer (Python)",
    "Location: Bengaluru (hybrid)",
    "Job Type: Full-time",
    "Experience: 5+ years",
    "",
    "Northwind is a payments platform used by 4,000 small businesses in India. We move money for merchants, and we care about the boring parts: ledgers that balance, settlement that arrives on time, and an API other teams can build on.",
    "",
    "What you'll do",
    "- Own the billing service end to end, from the API to the ledger tables behind it.",
    "- Design and version the public APIs that partners integrate against.",
    "- Review query plans and schema changes before they reach production.",
    "- Run the service in production, including the on-call rotation.",
    "- Mentor two engineers and set the review bar for the team.",
    "",
    "Requirements",
    "- 5+ years of production Python experience, with a service you owned.",
    "- Strong SQL and PostgreSQL. You have designed a schema, not just queried one.",
    "- Experience designing REST APIs that other teams depend on.",
    "- A testing practice you can describe: unit tests, integration tests, coverage.",
    "- Comfort with Docker, Kubernetes and CI/CD pipelines.",
    "",
    "Nice to have",
    "- Experience in payments, billing or fintech.",
    "- Kafka or another event streaming system.",
    "- Terraform and infrastructure as code.",
    "",
    "Benefits",
    "- Health cover for you and your family.",
    "- A learning budget each year.",
    "- Flexible hours and two days a week in the office."
  ].join("\n");

  /* ── persistence: a refresh should not cost the recruiter the JD ── */
  function save() {
    try {
      sessionStorage.setItem("shortlist.jd", state.jd);
      sessionStorage.setItem("shortlist.proposal", JSON.stringify(state.proposal));
      sessionStorage.setItem("shortlist.role", JSON.stringify(state.role));
    } catch (e) { /* private mode: the flow still works in memory */ }
  }

  function restore() {
    try {
      state.jd = sessionStorage.getItem("shortlist.jd") || "";
      var p = sessionStorage.getItem("shortlist.proposal");
      var r = sessionStorage.getItem("shortlist.role");
      state.proposal = p ? JSON.parse(p) : null;
      state.role = r ? JSON.parse(r) : null;
    } catch (e) { state.proposal = null; state.role = null; }
  }

  function note(id, text, bad) {
    var el = $(id);
    if (!el) return;
    el.textContent = text || "";
    el.style.color = bad ? "#FF9DAE" : "";
  }

  /* ── the rail ────────────────────────────────────────────── */
  function paintRail(current) {
    var html = STEPS.map(function (step, i) {
      var cls = step[0] === current ? "is-current" : (STEPS.findIndex(function (s) { return s[0] === current; }) > i ? "is-done" : "");
      return (i ? "<i></i>" : "") + '<span class="flowrail__step ' + cls + '">' + step[1] + "</span>";
    }).join("");
    ["#rail-role", "#rail-rubric", "#rail-intake"].forEach(function (sel) {
      var el = $(sel);
      if (el) el.innerHTML = html;
    });
  }

  /* ── 1. the role ─────────────────────────────────────────── */
  function renderRole() {
    paintRail("role");
    var box = $("#jd-text");
    if (box && !box.value) box.value = state.jd || "";
    renderFacts("#role-facts", state.proposal && state.proposal.facts);
    if (state.proposal && state.proposal.in_force) {
      note("#read-status", "The rubric in force has " + state.proposal.rubric.criteria.length +
        " criteria. Paste a new description to replace it.");
    } else if (state.proposal) {
      note("#read-status", "Read already. " + (state.proposal.rubric.criteria.length) +
        " criteria are waiting for your review.");
    }
  }

  function title(s) {
    var t = String(s || "").replace(/_/g, "-");
    return t ? t.charAt(0).toUpperCase() + t.slice(1) : "";
  }

  function renderFacts(sel, facts) {
    var el = $(sel);
    if (!el) return;
    if (!facts) { el.innerHTML = ""; return; }
    var bits = [];
    if (facts.title) bits.push(["Role", facts.title]);
    if (facts.seniority) bits.push(["Level", title(facts.seniority)]);
    if (facts.years) bits.push(["Years", facts.years + "+"]);
    if (facts.location) bits.push(["Place", facts.location]);
    if (facts.employment_type) bits.push(["Type", title(facts.employment_type)]);
    (facts.required || []).slice(0, 4).forEach(function (s) { bits.push(["Needs", s.label]); });
    (facts.optional || []).slice(0, 2).forEach(function (s) { bits.push(["Nice", s.label]); });
    el.innerHTML = bits.map(function (pair) {
      return '<span class="tag"><b>' + esc(pair[0]) + "</b> " + esc(pair[1]) + "</span>";
    }).join("");
  }

  async function readJd() {
    var text = ($("#jd-text") && $("#jd-text").value || "").trim();
    if (text.length < 60) {
      note("#read-status", "Paste the whole job description first, including what the person will do.", true);
      return;
    }
    var button = $("#read-jd");
    button.disabled = true;
    button.textContent = "Reading…";
    note("#read-status", "");
    try {
      var proposal = await API.proposeRubric(text);
      state.jd = text;
      state.proposal = proposal;
      state.role = null;
      save();
      renderRubric();
      window.SHORTLIST.show("rubric");
    } catch (err) {
      note("#read-status", err.message, true);
    } finally {
      button.disabled = false;
      button.textContent = "Read the job description";
    }
  }

  /* ── 2. the rubric ───────────────────────────────────────── */
  function sourceLine(proposal) {
    if (!proposal) return "";
    if (proposal.in_force) {
      var name = (proposal.rubric && proposal.rubric.name) || "this role";
      var version = (proposal.rubric && proposal.rubric.version) || "";
      return "The rubric in force for " + name + (version ? ", version " + version : "") +
        ". Every candidate in the shortlist was scored against these criteria. Paste a new job " +
        "description on the role step to replace it.";
    }
    if (proposal.source && proposal.source.indexOf("gemini") === 0) {
      return "Drafted by " + proposal.source + (proposal.model_id ? " (" + proposal.model_id + ")" : "") +
        ". Read every line: the model proposes, you decide.";
    }
    return "Drafted by the deterministic parser, with no model key set. It reads the sections and the " +
      "skills the description names. Read every line: this is the bar.";
  }

  /* The rubric screen shows the bar in force when one is saved and nothing has
     been pasted in this session. Otherwise a seeded database scores the queue
     against a rubric the screen claims does not exist. */
  async function hydrateRubric() {
    if (state.proposal) return;
    var roles = [];
    try { roles = await API.getRoles(); } catch (err) { return; }
    if (!roles || !roles.length) return;
    var selected = window.SHORTLIST && window.SHORTLIST.state && window.SHORTLIST.state.role;
    if (!selected && roles.length > 1) return;
    var roleId = selected || roles[0].role;
    try {
      var loaded = await API.getRubric(roleId);
      if (state.proposal || !loaded || !loaded.rubric) return;
      state.proposal = {
        rubric: loaded.rubric,
        facts: loaded.facts || {},
        source: loaded.source,
        warnings: loaded.warnings || [],
        in_force: true
      };
      state.role = { role: loaded.rubric.role, name: loaded.rubric.name, version: loaded.rubric.version,
                     criteria: (loaded.rubric.criteria || []).length };
      renderRubric();
    } catch (err) { /* leave the empty state in place */ }
  }

  function renderRubric() {
    paintRail("rubric");
    var p = state.proposal;
    if (!p) {
      $("#crits").innerHTML = '<p class="lede">No job description has been read yet. Go back and paste one.</p>';
      $("#rubric-facts").innerHTML = "";
      $("#rubric-lede").textContent = "";
      return;
    }
    $("#rubric-brand").textContent = p.rubric.name || "step two";
    $("#rubric-lede").textContent = sourceLine(p);
    renderFacts("#rubric-facts", p.facts);

    var rows = p.rubric.criteria.map(function (c, index) { return criterionRow(c, index); });
    $("#crits").innerHTML = rows.join("");
    updateWeights();

    if (p.warnings && p.warnings.length) {
      note("#read-status", p.warnings.join(" "), true);
    }
  }

  function criterionRow(c, index) {
    var ladder = [0, 1, 2, 3].map(function (level) {
      var value = (c.ladder && (c.ladder[level] || c.ladder[String(level)])) || "";
      return '<div class="crit__step"><b>' + level + "</b>" + esc(value) + "</div>";
    }).join("");
    var signals = (c.look_for || []).concat(c.signals || [])
      .filter(function (v, i, a) { return a.indexOf(v) === i; })
      .slice(0, 6)
      .map(function (s) { return '<span class="sig">' + esc(s) + "</span>"; }).join("");
    return (
      '<div class="crit" data-index="' + index + '">' +
        '<div>' +
          '<input class="crit__label" value="' + esc(c.label) + '" aria-label="Criterion name">' +
          '<div class="crit__id">' + esc(c.id) + "</div>" +
        "</div>" +
        '<input class="crit__weight" type="number" min="1" max="100" step="1" value="' + (c.weight || 0) +
          '" aria-label="Weight for ' + esc(c.label) + '">' +
        '<button class="crit__mh" type="button" aria-pressed="' + (c.must_have ? "true" : "false") + '">Must-have</button>' +
        '<button class="crit__drop" type="button" aria-label="Remove ' + esc(c.label) + '">' +
          '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg>' +
        "</button>" +
        '<div class="crit__ladder">' + ladder + "</div>" +
        '<div class="crit__signals">' + signals + "</div>" +
      "</div>"
    );
  }

  function readCriteria() {
    return $$("#crits .crit").map(function (row, index) {
      var origIdx = row.dataset.index != null ? parseInt(row.dataset.index, 10) : index;
      var source = state.proposal.rubric.criteria[origIdx] || {};
      return Object.assign({}, source, {
        label: $(".crit__label", row).value.trim(),
        weight: parseInt($(".crit__weight", row).value, 10) || 0,
        must_have: $(".crit__mh", row).getAttribute("aria-pressed") === "true"
      });
    });
  }

  function updateWeights() {
    var criteria = readCriteria();
    var total = criteria.reduce(function (sum, c) { return sum + (c.weight || 0); }, 0);
    var musts = criteria.filter(function (c) { return c.must_have; }).length;
    var bar = $("#weightbar");
    var ok = total === 100 && musts >= 1 && criteria.length >= 4;
    bar.textContent = "weights " + total + " / 100 · " + musts + " must-have" + (musts === 1 ? "" : "s") +
      " · " + criteria.length + " criteria";
    bar.classList.toggle("is-bad", !ok);
    $("#save-rubric").disabled = !ok;
    return { total: total, musts: musts, criteria: criteria, ok: ok };
  }

  async function saveRubric() {
    var check = updateWeights();
    if (!check.ok) {
      note("#read-status", "Weights must add up to 100, with at least one must-have and four criteria.", true);
      return;
    }
    var button = $("#save-rubric");
    button.disabled = true;
    button.textContent = "Saving…";
    var rubric = Object.assign({}, state.proposal.rubric, { criteria: check.criteria });
    try {
      var saved = await API.saveRole(state.jd, rubric);
      state.role = saved;
      state.proposal.rubric = rubric;
      save();
      renderIntake();
      window.SHORTLIST.show("intake");
    } catch (err) {
      note("#read-status", err.message, true);
      button.disabled = false;
      button.textContent = "Save rubric and continue";
    }
  }

  /* ── 3. the resumes ──────────────────────────────────────── */
  function renderIntake() {
    paintRail("intake");
    if (state.role) {
      $("#intake-role").textContent = (state.role.name || state.role.role) + " · v" + state.role.version;
      $("#intake-lede").textContent = "Every file is parsed, read for claims with a verbatim quote, and " +
        "scored against the rubric you saved (" + state.role.criteria + " criteria). You watch each one land.";
    } else {
      $("#intake-role").textContent = "step three";
      $("#intake-lede").textContent = "Read a job description and save its rubric first. Nothing is scored " +
        "against a rubric that was not reviewed.";
    }
    $("#open-shortlist").disabled = !state.job || state.job.state !== "finished";
  }

  function fileRow(item) {
    var percent = { queued: 4, reading: 18, extracting: 52, scoring: 78, drafting: 90, done: 100,
      duplicate: 100, error: 100, flagged: 100, needs_ocr: 100 }[item.state] || 4;
    var label = {
      queued: "queued", reading: "reading", extracting: "reading claims", scoring: "scoring",
      drafting: "drafting", done: "scored", duplicate: "already in the system", error: "failed",
      flagged: "flagged · score refused", needs_ocr: "can't read · needs OCR"
    }[item.state] || item.state;
    var meta = [];
    if (item.score != null) meta.push("score " + Math.round(item.score));
    if (item.claims != null) meta.push(item.claims + " claims");
    if (item.blocked_by && item.blocked_by.length) meta.push("blocked on " + item.blocked_by.join(", "));
    if (item.error) meta.push(item.error);
    if (item.flag && item.flag.findings && item.flag.findings.length) {
      meta.push("“" + item.flag.findings[0].excerpt.slice(0, 90) + "…”");
    }
    var cls = item.state === "error" ? " is-error"
      : item.state === "flagged" ? " is-flagged"
      : item.state === "needs_ocr" ? " is-unreadable"
      : (item.state === "done" || item.state === "duplicate" ? " is-done" : "");
    return '<div class="frow' + cls + '">' +
      '<div><div class="frow__name">' + esc(item.filename) + "</div>" +
      '<div class="frow__meta">' + esc(meta.join(" · ") || "waiting") + "</div></div>" +
      '<span class="frow__state">' + esc(label) + "</span>" +
      '<span class="frow__bar"><i style="width:' + percent + '%"></i></span>' +
      "</div>";
  }

  function paintJob(job) {
    state.job = job;
    $("#frows").innerHTML = job.items.map(fileRow).join("");
    var done = job.done || 0;
    var total = job.total || job.items.length;
    note("#intake-status", job.state === "finished"
      ? done + " of " + total + " finished."
      : "scoring " + done + " of " + total + "…");
    $("#open-shortlist").disabled = job.state !== "finished" || !job.items.some(function (item) {
      return item.state === "done" || item.state === "duplicate";
    });
  }

  async function upload(files) {
    if (!state.role) {
      note("#intake-status", "Save the rubric first, so the resumes are scored against a reviewed bar.", true);
      return;
    }
    if (!files || !files.length) return;
    state.files = files;
    $("#frows").innerHTML = Array.prototype.map.call(files, function (f) {
      return fileRow({ filename: f.name, state: "queued" });
    }).join("");
    note("#intake-status", "uploading…");
    try {
      var job = await API.uploadBatch(state.role.role, files, function (share) {
        note("#intake-status", "uploading " + Math.round(share * 100) + "%");
      });
      paintJob(job);
      pollJob(job.job_id);
    } catch (err) {
      note("#intake-status", err.message, true);
    }
  }

  function pollJob(jobId) {
    clearTimeout(state.poll);
    API.getBatch(jobId).then(function (job) {
      paintJob(job);
      if (job.state !== "finished") {
        state.poll = setTimeout(function () { pollJob(jobId); }, 600);
      }
    }).catch(function (err) {
      note("#intake-status", err.message, true);
    });
  }

  function openShortlist() {
    window.SHORTLIST.state.role = state.role ? state.role.role : null;
    window.SHORTLIST.refreshQueue(state.role ? state.role.role : null);
    window.SHORTLIST.show("queue");
  }

  /* ── 4. the posting ──────────────────────────────────────── */
  function postMarkup(body) {
    var s = body.sections || {};
    var meta = body.meta || {};
    var html = "<h1>" + esc(meta.title || "Untitled role") + "</h1>" +
      '<div class="postmeta">' + esc(meta.line || "") + "</div>";
    function block(title, items, ordered) {
      if (!items || !items.length) return "";
      var inner = items.map(function (item) {
        var text = String(item);
        var filled = text.charAt(0) === "[" && text.charAt(text.length - 1) === "]";
        return "<li>" + (filled ? '<span class="fill">' + esc(text) + "</span>" : esc(text)) + "</li>";
      }).join("");
      return "<h2>" + title + "</h2>" + (ordered ? "<ul>" + inner + "</ul>" : "<ul>" + inner + "</ul>");
    }
    (s.about || []).forEach(function (paragraph) { html += "<p>" + esc(paragraph) + "</p>"; });
    html += block("What you'll do", s.responsibilities);
    html += block("What we're looking for", s.requirements);
    html += block("Nice to have", s.nice_to_haves);
    html += block("What we offer", s.what_we_offer);
    (s.how_to_apply || []).forEach(function (paragraph) { html += "<h2>How to apply</h2><p>" + esc(paragraph) + "</p>"; });
    return html;
  }

  function platformCard(p) {
    var real = p.url && p.url.indexOf("yourcompany") === -1;
    return '<div class="plat">' +
      '<div class="plat__top"><span class="plat__name">' + esc(p.name) + "</span>" +
        '<span class="plat__kind">' + esc(p.kind) + "</span></div>" +
      '<p class="plat__why">' + esc(p.why) + "</p>" +
      (real ? '<a class="plat__link" href="' + esc(p.url) + '" target="_blank" rel="noopener">' + esc(p.url.replace(/^https?:\/\//, "")) + "</a>"
            : '<span class="plat__link">' + esc(p.url.replace(/^https?:\/\//, "")) + " · your own domain</span>") +
      "</div>";
  }

  function renderPosting(body) {
    state.posting = body;
    $("#draft-banner").textContent = body.draft_notice;
    $("#post-body").innerHTML = postMarkup(body);
    $("#plat-lede").textContent = body.platforms && body.platforms.primary.length
      ? "Chosen from the role's seniority, location and contract type. Each one carries the reason it is here."
      : "";
    $("#plats").innerHTML = ((body.platforms && body.platforms.primary) || []).map(platformCard).join("");
    $("#plats-optional").innerHTML = ((body.platforms && body.platforms.optional) || []).map(platformCard).join("");
    var notes = [];
    if (body.notes && body.notes.length) notes.push("<b>Before you publish:</b> " + esc(body.notes.join(" ")));
    if (body.dropped && body.dropped.length) {
      notes.push("<b>Removed because your job description did not support it:</b> " +
        esc(body.dropped.join(" ")));
    }
    notes.push("<b>Written by:</b> " + esc(body.source || "the deterministic composer"));
    $("#post-notes").innerHTML = notes.join("<br>");
    note("#post-status", "");
  }

  async function loadPosting() {
    if (!state.jd) {
      note("#post-status", "");
      var panel = document.querySelector(".panel--post");
      if (panel) panel.hidden = true;
      var body = $("#post-body");
      if (body) body.innerHTML = '<p class="lede">There is no job description yet. Read one first, ' +
        'then this screen writes the posting from it.</p>' +
        '<button class="ghost" type="button" data-nav="role">Paste a job description</button>';
      return;
    }
    var hiddenPanel = document.querySelector(".panel--post");
    if (hiddenPanel) hiddenPanel.hidden = false;
    var roleId = state.role ? state.role.role : (state.proposal ? state.proposal.rubric.role : "role");
    note("#post-status", "writing…");
    try {
      renderPosting(await API.getPosting(roleId, state.jd));
    } catch (err) {
      note("#post-status", err.message, true);
    }
  }

  function copyPosting() {
    var text = $("#post-body").innerText.trim();
    var done = function () { note("#post-status", "Copied. It keeps the draft notice off; the page has it."); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(function () { fallbackCopy(text, done); });
    } else {
      fallbackCopy(text, done);
    }
  }

  function fallbackCopy(text, done) {
    var area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try { document.execCommand("copy"); done(); }
    catch (e) { note("#post-status", "Copy failed; select the text and copy it.", true); }
    document.body.removeChild(area);
  }

  function downloadPosting() {
    var text = $("#post-body").innerText.trim();
    var blob = new Blob(["> DRAFT\n\n" + text + "\n"], { type: "text/markdown" });
    var link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = ((state.posting && state.posting.meta && state.posting.meta.title) || "job-posting")
      .toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") + ".md";
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    note("#post-status", "Downloaded as markdown.");
  }

  /* ── wiring ──────────────────────────────────────────────── */
  function onShow(view) {
    if (view === "role") renderRole();
    if (view === "rubric") renderRubric();
    if (view === "intake") renderIntake();
    if (view === "posting") { if (!state.posting) loadPosting(); }
  }

  function wire() {
    var read = $("#read-jd");
    if (read) read.addEventListener("click", readJd);

    var example = $("#role-example");
    if (example) example.addEventListener("click", function () {
      $("#jd-text").value = EXAMPLE_JD;
      state.jd = EXAMPLE_JD;
      save();
      note("#read-status", "Example JD loaded. Read it, then edit anything you like.");
    });

    var jd = $("#jd-text");
    if (jd) jd.addEventListener("input", function () { state.jd = jd.value; save(); });

    document.addEventListener("click", function (e) {
      var mh = e.target.closest(".crit__mh");
      if (mh) {
        mh.setAttribute("aria-pressed", mh.getAttribute("aria-pressed") === "true" ? "false" : "true");
        updateWeights();
        return;
      }
      var drop = e.target.closest(".crit__drop");
      if (drop) {
        drop.closest(".crit").remove();
        updateWeights();
        return;
      }
      if (e.target.closest("#save-rubric")) { saveRubric(); return; }
      if (e.target.closest("#write-posting")) {
        loadPosting();
        window.SHORTLIST.show("posting");
        return;
      }
      if (e.target.closest("#open-shortlist")) { openShortlist(); return; }
      if (e.target.closest("#copy-post")) { copyPosting(); return; }
      if (e.target.closest("#download-post")) { downloadPosting(); return; }
      if (e.target.closest("#regen-post")) { loadPosting(); return; }
    });

    document.addEventListener("input", function (e) {
      if (e.target.classList && (e.target.classList.contains("crit__weight") ||
          e.target.classList.contains("crit__label"))) {
        updateWeights();
      }
    });

    var drop = $("#drop");
    var input = $("#file-input");
    if (drop && input) {
      drop.addEventListener("click", function () { input.click(); });
      drop.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); }
      });
      input.addEventListener("change", function () { upload(input.files); });
      ["dragenter", "dragover"].forEach(function (name) {
        drop.addEventListener(name, function (e) { e.preventDefault(); drop.classList.add("is-over"); });
      });
      ["dragleave", "drop"].forEach(function (name) {
        drop.addEventListener(name, function (e) { e.preventDefault(); drop.classList.remove("is-over"); });
      });
      drop.addEventListener("drop", function (e) {
        if (e.dataTransfer && e.dataTransfer.files) upload(e.dataTransfer.files);
      });
    }

    restore();
    if (state.jd && $("#jd-text")) $("#jd-text").value = state.jd;
    hydrateRubric();
  }

  window.FLOW = { onShow: onShow, state: state, example: EXAMPLE_JD };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire);
  else wire();
})();
