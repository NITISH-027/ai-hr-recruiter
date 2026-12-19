/* ============================================================
   api.js — every backend call goes through here.

   Live mode talks to the endpoints in README.md. Demo mode runs
   with no server at all and serves the fixtures, so the build can
   be opened straight from the file system.

   Field aliases are tolerated on purpose: the backend has shipped
   score / fit_score / total, quote / evidence / snippet, and
   criteria / dimensions at different times. Normalising happens in
   one place, below, so the UI never sees a raw payload.
   ============================================================ */
(function (global) {
  "use strict";

  var cfg = global.SHORTLIST_CONFIG || {};
  /* Live is the default: this page is served by the app, so the app's own data is
     what it must show. Demo fixtures are opt-in (?demo=1 or mode:"demo") and say
     so on screen. The old default was the other way round, and a bare URL then
     showed fixture candidates behind a live-looking interface. */
  var MODE = (cfg.mode === "demo" || /[?&]demo=1(&|$)/.test(location.search)) ? "demo" : "live";
  var LIVE = MODE === "live";

  var API_BASE = cfg.apiBase || "";

  function pick(obj) {
    for (var i = 1; i < arguments.length; i++) {
      var k = arguments[i];
      if (obj && obj[k] !== undefined && obj[k] !== null) return obj[k];
    }
    return undefined;
  }
  function num(v, fallback) {
    var n = typeof v === "string" ? parseFloat(v) : v;
    return typeof n === "number" && isFinite(n) ? n : fallback;
  }

  function normaliseCriterion(c, i) {
    var quote = pick(c, "quote", "evidence", "snippet", "source_quote", "excerpt");
    var score = num(pick(c, "score", "value", "points"), 0);
    var gap = pick(c, "gap", "missing", "blocked", "no_evidence");
    if (gap === undefined) gap = !quote && score === 0;
    return {
      key: pick(c, "key", "id", "slug") || "c" + i,
      name: pick(c, "name", "label", "criterion", "title") || "Criterion",
      weight: num(pick(c, "weight", "importance"), null),
      level: num(pick(c, "level"), null),
      level_label: pick(c, "level_label") || "",
      reason: pick(c, "reason") || "",
      reason_code: pick(c, "reason_code") || "",
      evidence_strength: pick(c, "evidence_strength") || null,
      listed_only: !!pick(c, "listed_only"),
      stuffed: !!pick(c, "stuffed"),
      what_would_raise: pick(c, "what_would_raise") || "",
      score: score,
      page: num(pick(c, "page", "page_number", "source_page", "doc_page"), null),
      quote: quote || null,
      gap: !!gap,
      gap_note: pick(c, "gap_note", "gap_copy", "note") || null
    };
  }

  function normaliseCandidate(raw) {
    var crit = pick(raw, "criteria", "dimensions", "scores", "rubric_scores") || [];
    var name = pick(raw, "name", "candidate_name", "full_name") || "Candidate";
    /* a refused score is not a zero: keep "no score" distinct all the way to the page */
    var rawScore = pick(raw, "score", "fit_score", "total", "overall");
    var score = (rawScore === undefined || rawScore === null) ? null : num(rawScore, null);
    var gaps = (pick(raw, "gaps", "missing_must_haves") || []).map(function (g) {
      return { name: pick(g, "name", "label") || "Gap", note: pick(g, "note", "copy", "message") || "" };
    });
    return {
      id: pick(raw, "id", "candidate_id", "slug") || name.toLowerCase().replace(/[^a-z0-9]+/g, "-"),
      name: name,
      score: score,
      headline: pick(raw, "headline", "summary", "reason", "one_liner") || "",
      status: pick(raw, "status", "state") || "waiting",
      state: pick(raw, "state", "status") || "",
      blocked: !!pick(raw, "blocked", "is_blocked", "has_gaps"),
      blocked_by: pick(raw, "blocked_by", "blockers") || [],
      document: pick(raw, "document", "document_name", "resume_file") || "",
      role_id: pick(raw, "role_id") || "",
      role_name: pick(raw, "role_name", "role_title", "role") || "",
      rubric_version: pick(raw, "rubric_version", "rubric") || "",
      has_draft: !!pick(raw, "has_draft", "draft_ready"),
      evidence: pick(raw, "evidence") || [],
      flagged: !!pick(raw, "flagged"),
      injection: pick(raw, "injection") || null,
      stuffing: pick(raw, "stuffing") || null,
      gap_facts: pick(raw, "gap_facts") || null,
      criteria: crit.map(normaliseCriterion),
      gaps: gaps
    };
  }

  function normaliseDraft(raw) {
    var body = pick(raw, "body", "text", "content");
    if (Array.isArray(body)) body = body.join("\n\n");
    return {
      id: pick(raw, "id", "draft_id") || "draft",
      candidate_id: pick(raw, "candidate_id", "candidate") || "",
      to_name: pick(raw, "to_name", "recipient_name", "recipient") || "",
      to_email: pick(raw, "to_email", "recipient_email") || "",
      subject: pick(raw, "subject", "subject_line") || "",
      body: body || "",
      sender: pick(raw, "sender", "from", "mailer_from") || "",
      hash: pick(raw, "hash", "draft_hash", "sha256") || null,
      status: pick(raw, "status", "draft_status") || "waiting",
      sent_at: pick(raw, "sent_at", "sent") || null,
      message_id: pick(raw, "message_id") || null,
      sent_to: pick(raw, "sent_to", "recipient_email") || ""
    };
  }

  function delay(ms) {
    return new Promise(function (r) { setTimeout(r, ms); });
  }

  /* A live page that cannot reach the API says so. It never falls back to the
     fixtures: fixture data behind a live-looking screen is the defect this guards. */
  function markOffline(on) {
    API.offline = !!on;
    if (on && API.onOffline) API.onOffline();
    if (!on && API.onOnline) API.onOnline();
  }

  async function request(path) {
    var res;
    try {
      res = await fetch(API_BASE + path, { headers: { accept: "application/json" }, credentials: "same-origin" });
    } catch (e) {
      markOffline(true);
      throw e;
    }
    if (!res.ok) throw new Error(path + " → " + res.status);
    markOffline(false);
    return res.json();
  }

  var F = global.FIXTURES;

  var API = {
    mode: MODE,
    offline: false,

    async getToday() {
      if (!LIVE) {
        await delay(60);
        return {
          reviewer: F.org.first_name,
          waiting: F.today.waiting,
          blocked: F.today.blocked,
          drafts: F.today.drafts,
          sparkline: F.today.sparkline,
          blocked_track: F.today.blocked_track,
          drafts_track: F.today.drafts_track
        };
      }
      try {
        var d = await request("/api/today");
        return {
          reviewer: pick(d, "reviewer", "first_name", "user") || "there",
          waiting: num(pick(d, "waiting", "waiting_on_you", "queue_count"), 0),
          blocked: num(pick(d, "blocked", "blocked_count"), 0),
          drafts: num(pick(d, "drafts", "drafts_count"), 0),
          sparkline: pick(d, "sparkline", "trend") || [],
          blocked_track: pick(d, "blocked_track") || null,
          drafts_track: pick(d, "drafts_track") || null
        };
      } catch (e) {
        console.warn("[api] today failed:", e.message);
        markOffline(true);
        return null;                      /* the screen says it cannot reach the API */
      }
    },

    async getQueue(filter, role) {
      if (!LIVE) {
        await delay(40);
        var list = F.candidates.slice();
        if (filter === "blocked") list = list.filter(function (c) { return c.blocked; });
        return list.map(function (c) { return Object.assign({}, c); });
      }
      try {
        var qs = [];
        if (filter === "blocked") qs.push("filter=blocked");
        if (role) qs.push("role=" + encodeURIComponent(role));
        var d = await request("/api/candidates" + (qs.length ? "?" + qs.join("&") : ""));
        var rows = Array.isArray(d) ? d : pick(d, "candidates", "items", "results") || [];
        return rows.map(normaliseCandidate);
      } catch (e) {
        console.warn("[api] queue failed:", e.message);
        markOffline(true);
        return null;
      }
    },

    async getCandidate(id) {
      if (!LIVE) {
        await delay(40);
        var found = F.candidates.filter(function (c) { return c.id === id; })[0];
        return found ? Object.assign({}, found) : null;
      }
      try {
        return normaliseCandidate(await request("/api/candidates/" + encodeURIComponent(id)));
      } catch (e) {
        console.warn("[api] candidate failed:", e.message);
        markOffline(true);
        return null;
      }
    },

    async setOverride(candidateId, criterion, level, reason, previewOnly) {
      var res = await fetch(API_BASE + "/api/candidates/" + encodeURIComponent(candidateId) + "/override", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ criterion: criterion, level: level, reason: reason, preview_only: !!previewOnly })
      });
      var body = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(body.detail || ("could not save the override (" + res.status + ")"));
      return body;
    },

    async approveRule(roleId, rule, sourceApplicationId, reason) {
      var res = await fetch(API_BASE + "/api/roles/" + encodeURIComponent(roleId) + "/rules", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ rule: rule, source_application_id: sourceApplicationId || "", reason: reason || "" })
      });
      var body = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(body.detail || ("could not approve rule (" + res.status + ")"));
      return body;
    },

    async reapplyRules(runId) {
      var res = await fetch(API_BASE + "/api/runs/" + encodeURIComponent(runId) + "/reapply", {
        method: "POST", headers: { "content-type": "application/json" }
      });
      var body = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(body.detail || ("could not reapply (" + res.status + ")"));
      return body;
    },

    async getRuns(roleId) {
      if (!LIVE) return [];
      try {
        var qs = roleId ? ("?role=" + encodeURIComponent(roleId)) : "";
        return (await request("/api/runs" + qs)) || [];
      } catch (e) {
        API.lastError = e.message;
        return null;
      }
    },

    async answerQuestion(runId, questionId, answer, text) {
      var res = await fetch(API_BASE + "/api/runs/" + encodeURIComponent(runId) + "/answer", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ question_id: questionId, answer: answer, text: text || "" })
      });
      var body = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(body.detail || ("could not answer (" + res.status + ")"));
      return body;
    },

    async getRun(id) {
      if (!LIVE) return null;
      try { return await request("/api/runs/" + encodeURIComponent(id)); } catch (e) { return null; }
    },

    async startRun(goal, roleId) {
      var res = await fetch(API_BASE + "/api/runs", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ goal: goal, role_id: roleId || null })
      });
      var body = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(body.detail || ("could not start a run (" + res.status + ")"));
      return body;
    },

    async deleteCandidate(candidateId) {
      if (!LIVE) { await delay(120); return { id: candidateId, deleted: true }; }
      var res = await fetch(API_BASE + "/api/candidates/" + encodeURIComponent(candidateId),
        { method: "DELETE", headers: { accept: "application/json" }, credentials: "same-origin" });
      var body = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(body.detail || ("could not delete (" + res.status + ")"));
      return body;
    },

    async getDraft(candidateId) {
      if (!LIVE) {
        await delay(40);
        var d = F.drafts[candidateId];
        return { draft: d ? normaliseDraft(Object.assign({}, d, { body: d.body.slice() })) : null, reason: "" };
      }
      /* the reason a candidate has no draft is part of the answer: the screen
         says why, at render time, instead of answering a click with nothing */
      try {
        var res = await fetch(API_BASE + "/api/candidates/" + encodeURIComponent(candidateId) + "/draft",
          { headers: { accept: "application/json" }, credentials: "same-origin" });
        var payload = await res.json().catch(function () { return {}; });
        if (!res.ok) return { draft: null, reason: payload.detail || "" };
        return { draft: normaliseDraft(payload), reason: "" };
      } catch (e) {
        return { draft: null, reason: "" };
      }
    },

    async sendDraft(draft, hash) {
      if (!LIVE) {
        await delay(650);
        return { ok: true, demo: true, sent_at: new Date().toISOString(), message_id: "demo-" + hash };
      }
      var res = await fetch(API_BASE + "/api/drafts/" + encodeURIComponent(draft.id) + "/send", {
        method: "POST",
        headers: { "content-type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ hash: hash, body: draft.body, subject: draft.subject, to: draft.to_email })
      });
      if (!res.ok) throw new Error("send failed: " + res.status);
      return res.json();
    }
  };

  /* ── the hiring flow: JD, rubric, posting, batch ────────── */
  Object.assign(API, {
    async getRoles() {
      if (!LIVE) return [];
      return request("/api/roles");
    },

    async getRubric(roleId) {
      return request("/api/roles/" + encodeURIComponent(roleId) + "/rubric");
    },

    async proposeRubric(jdText) {
      var res = await fetch(API_BASE + "/api/roles/propose", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ jd_text: jdText })
      });
      var body = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(body.detail || ("could not read the JD (" + res.status + ")"));
      return body;
    },

    async saveRole(jdText, rubric) {
      var res = await fetch(API_BASE + "/api/roles", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ jd_text: jdText, rubric: rubric })
      });
      var body = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(body.detail || ("could not save the rubric (" + res.status + ")"));
      return body;
    },

    async getStoredJd(roleId) {
      try { return (await request("/api/roles/" + encodeURIComponent(roleId) + "/jd")).jd_text; }
      catch (e) { return null; }
    },

    async getPosting(roleId, jdText) {
      var res = await fetch(API_BASE + "/api/roles/" + encodeURIComponent(roleId) + "/posting", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ jd_text: jdText || "" })
      });
      var body = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(body.detail || ("could not write the posting (" + res.status + ")"));
      return body;
    },

    /* XHR, because upload progress is the whole point of the batch screen */
    uploadBatch(roleId, files, onProgress) {
      return new Promise(function (resolve, reject) {
        var form = new FormData();
        form.append("role_id", roleId);
        Array.prototype.forEach.call(files, function (f) { form.append("files", f, f.name); });
        var xhr = new XMLHttpRequest();
        xhr.open("POST", API_BASE + "/api/intake/batch");
        xhr.upload.onprogress = function (e) {
          if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
        };
        xhr.onload = function () {
          var body = {};
          try { body = JSON.parse(xhr.responseText); } catch (e) {}
          if (xhr.status >= 200 && xhr.status < 300) resolve(body);
          else reject(new Error(body.detail || ("upload failed (" + xhr.status + ")")));
        };
        xhr.onerror = function () { reject(new Error("upload failed: the server did not answer")); };
        xhr.send(form);
      });
    },

    async getBatch(jobId) {
      return request("/api/intake/batch/" + encodeURIComponent(jobId));
    },

    async getAlmost(role) {
      if (!LIVE) return [];
      try { return await request("/api/almost" + (role ? "?role=" + encodeURIComponent(role) : "")); }
      catch (e) { console.warn("[api] almost failed:", e.message); return []; }
    },

    async getFlags() {
      if (!LIVE) return [];
      try { return await request("/api/flags"); }
      catch (e) { console.warn("[api] flags failed:", e.message); API.lastError = e.message; return null; }
    },

    async getUnreadable() {
      if (!LIVE) return [];
      try { return await request("/api/unreadable"); }
      catch (e) { console.warn("[api] unreadable failed:", e.message); API.lastError = e.message; return null; }
    },

    async dismissFlag(candidateId, reason) {
      var res = await fetch(API_BASE + "/api/candidates/" + encodeURIComponent(candidateId) + "/dismiss-flag", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ reason: reason })
      });
      var body = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(body.detail || ("could not dismiss the flag (" + res.status + ")"));
      return body;
    }
  });

  global.API = API;
})(window);
