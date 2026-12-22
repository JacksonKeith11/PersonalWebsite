// The translator's page (/books/translate): start, pause and steer translations, and edit their
// glossaries. The work runs in the translator service; this polls its state every few seconds.
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const API = "/books/translate/api";
  const POLL = 5000;
  const cards = new Map(); // project id -> {root, refs}
  let models = {};
  let timer;

  function el(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children.filter((c) => c != null));
    return node;
  }

  function notice(text, isError = false) {
    const n = $("#notice");
    n.hidden = !text;
    n.textContent = text || "";
    n.classList.toggle("err", isError);
  }

  async function call(path, method = "GET", body) {
    const r = await fetch(API + path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
      cache: "no-store",
    });
    if (r.status === 401) {
      location.reload(); // signed out: the page shows the right login
      throw new Error("Not signed in");
    }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || `Request failed (${r.status})`);
    return data;
  }

  const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  function when(t) {
    const d = new Date(t * 1000);
    const today = new Date().toDateString() === d.toDateString();
    return today ? clock(t) : d.toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
  }

  function stateLine(p) {
    const s = p.status;
    if (s.stage === "taste" && s.state === "working") return s.detail;
    if (p.paused) return s.state === "working" ? "Pausing after the current chapter…" : "Paused";
    switch (s.state) {
      case "working": return s.detail || "Working…";
      case "waiting": return s.error ? `Can't reach Claude. Trying again at ${when(s.waiting_until)}` : `Waiting for the plan's usage limit to reset, until about ${when(s.waiting_until)}`;
      case "done": return p.target ? `Done up to chapter ${p.target}` : "Finished";
      case "error": return `Stopped: ${s.error || "something went wrong"}`;
      case "paused": return "Paused";
      default: return "Starting…";
    }
  }

  function modelSelect(value) {
    const sel = el("select");
    for (const [id, name] of Object.entries(models)) sel.append(el("option", { value: id, textContent: name, selected: id === value }));
    return sel;
  }

  function build(p) {
    const r = {};
    r.title = el("h2");
    r.bar = el("div", { className: "bar" }, el("i"));
    r.count = el("p", { className: "count" });
    r.state = el("p", { className: "state" });
    r.pause = el("button", { className: "btn", type: "button" });
    r.read = el("a", { className: "btn", textContent: "Read" });
    r.taste = el("a", { className: "btn", textContent: "Taste test", href: `/books/translate/taste/${p.id}` });
    r.retry = el("button", { className: "btn", type: "button", textContent: "Try again" });
    r.failed = el("div", { className: "failed" });

    r.pause.addEventListener("click", () => change(p.id, { paused: !r.paused }));
    r.retry.addEventListener("click", () => change(p.id, { retry: true }, "Trying again"));

    // Settings
    r.model = modelSelect(p.model);
    r.target = el("input", { type: "number", min: 1, inputmode: "numeric", placeholder: "whole book", value: p.target || "" });
    r.polish = el("input", { type: "checkbox", checked: !!p.polish });
    r.review = el("input", { type: "checkbox", checked: !!p.review });
    const save = el("button", { className: "btn primary", type: "submit", textContent: "Save" });
    const del = el("button", { className: "btn danger", type: "button", textContent: "Delete translation" });
    const form = el("form", { className: "settings" },
      el("label", {}, "Model ", r.model),
      el("label", {}, "Stop after chapter ", r.target),
      el("label", { className: "check" }, r.polish, " Polish the English"),
      el("label", { className: "check" }, r.review, " Check each chapter's meaning"),
      save);
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      change(p.id, { model: r.model.value, target: r.target.value ? Number(r.target.value) : null, polish: r.polish.checked, review: r.review.checked }, "Saved");
    });
    del.addEventListener("click", async () => {
      if (!confirm("Delete this translation's progress? The English book stays in your library.")) return;
      try {
        await call(`/projects/${p.id}`, "DELETE");
        cards.get(p.id)?.root.remove();
        cards.delete(p.id);
        refresh();
      } catch (err) {
        notice(err.message, true);
      }
    });
    const settings = el("details", {}, el("summary", { textContent: "Settings" }), form,
      el("p", { className: "hint", textContent: "Changing the model also redoes the chapters already translated. Lighter models use less of the plan." }),
      el("p", { className: "hint", textContent: "Polishing edits each new chapter to read like a novel. Checking the meaning then compares it with the Chinese and redoes any sentence that says something else, so leave it on if you polish. Together they add about five to eight requests per chapter. Changes here apply to chapters translated from now on." }), del);

    // Glossary
    r.gloss = el("div", { className: "gloss" });
    r.edits = el("p", { className: "hint" });
    r.shared = el("ul", { className: "hint" });
    r.sharedBox = el("details", { hidden: true }, el("summary", { textContent: "Worth a look" }),
      el("p", { className: "hint", textContent: "Different Chinese terms with the same English. That's fine when they mean the same thing; if not, change one." }), r.shared);
    const glossary = el("details", {}, el("summary", { textContent: "Glossary" }), r.edits, r.sharedBox, r.gloss);
    glossary.addEventListener("toggle", () => glossary.open && loadGlossary(p.id));

    // What the checks still flagged in translated chapters
    r.warnSummary = el("summary", { textContent: "Warnings" });
    r.warnList = el("div", { className: "warnings" });
    r.warnings = el("details", {}, r.warnSummary,
      el("p", { className: "hint", textContent: "Problems the checks still found after one repair, such as a glossary name not used in any form, or a paragraph left out as an author's note. The chapters were kept. If a different word is right there, add it to the term's \"Also accept\" in the glossary; otherwise check the wording in the reader. [0] is the title, [1] the first paragraph of the Chinese; the reader joins some paragraphs, so it can be a few behind." }),
      r.warnList);
    r.warnings.addEventListener("toggle", () => r.warnings.open && loadWarnings(p.id));

    // Activity
    r.log = el("ol", { className: "log" });
    const activity = el("details", {}, el("summary", { textContent: "Activity" }), r.log);

    const root = el("section", { className: "card project" },
      r.title, r.bar, r.count, r.state,
      el("div", { className: "actions" }, r.pause, r.read, r.taste, r.retry),
      r.failed, settings, glossary, r.warnings, activity);
    $("#projects").append(root);
    cards.set(p.id, { root, r, entries: [] });
  }

  function update(p) {
    if (!cards.has(p.id)) build(p);
    const { r } = cards.get(p.id);
    const s = p.status;
    r.paused = p.paused;
    r.title.textContent = p.title;
    const total = s.chapters || 0;
    const done = s.translated || 0;
    r.bar.firstChild.style.width = total ? `${(100 * done) / total}%` : "0";
    r.count.textContent = total ? `${done} of ${total} chapters translated` + (s.stale ? ` · ${s.stale} to redo after glossary or translator changes` : "") : "Reading the book…";
    r.state.textContent = stateLine(p);
    r.state.classList.toggle("err", s.state === "error" && !p.paused);
    r.pause.textContent = p.paused ? "Resume" : "Pause";
    r.read.hidden = !p.english;
    if (p.english) r.read.href = `/books/read/${p.english.id}`;
    r.taste.hidden = !done;
    const failed = s.failed || [];
    r.retry.hidden = !(failed.length || s.state === "error" || s.state === "waiting");
    r.retry.textContent = s.state === "waiting" ? "Try now" : "Try again";
    r.failed.hidden = !failed.length;
    r.failed.replaceChildren(...(failed.length ? [
      el("p", { textContent: "Skipped after failing twice (Try again to retry):" }),
      el("ul", {}, ...failed.map((f) => el("li", {}, el("b", { textContent: f.label }), f.error ? ` — ${f.error}` : ""))),
    ] : []));
    const warnKey = `${s.warned || 0}/${s.warnings || 0}/${s.published || 0}`;
    r.warnSummary.textContent = s.warnings ? `Warnings (${s.warnings} in ${s.warned} chapter${s.warned === 1 ? "" : "s"})` : "Warnings (none)";
    if (r.warnings.open && r.warnKey !== warnKey) loadWarnings(p.id);
    r.warnKey = warnKey;
    r.edits.textContent = p.pending_edits ? `${p.pending_edits} glossary change(s) waiting; they apply before the next chapter starts.` : "Tap a term to change its English. Chapters already translated get only the paragraphs that need it changed.";
    if (document.activeElement !== r.model) r.model.value = p.model;
    const shared = s.glossary_notes || [];
    r.sharedBox.hidden = !shared.length;
    r.shared.replaceChildren(...shared.map((t) => el("li", { textContent: t })));
    if (document.activeElement !== r.polish) r.polish.checked = !!p.polish;
    if (document.activeElement !== r.review) r.review.checked = !!p.review;
    if (document.activeElement !== r.target) r.target.value = p.target || "";

    const lines = (s.log || []).slice().reverse();
    r.log.replaceChildren(...lines.map(([t, msg]) => el("li", {}, el("time", { textContent: when(t) }), " ", msg)));
  }

  async function change(id, body, done) {
    try {
      update(await call(`/projects/${id}`, "POST", body));
      if (done) notice(done);
    } catch (err) {
      notice(err.message, true);
    }
  }

  // ------------------------------------------------------------------ warnings

  async function loadWarnings(id) {
    const { r } = cards.get(id);
    let found;
    try {
      found = await call(`/projects/${id}/warnings`);
    } catch (err) {
      notice(err.message, true);
      return;
    }
    r.warnList.replaceChildren(...(found.length ? found.map((c) => el("section", {},
      el("h3", { textContent: `${c.label}${c.title ? ` · ${c.title}` : ""}` }),
      c.retried ? el("p", { className: "hint", textContent: "Translated a second time in full after the first try came back misnumbered." }) : null,
      el("ul", {}, ...c.warnings.map((w) => el("li", { textContent: w }))))) : [el("p", { className: "hint", textContent: "No warnings." })]));
  }

  // ------------------------------------------------------------------ glossary

  async function loadGlossary(id) {
    const card = cards.get(id);
    try {
      card.entries = await call(`/projects/${id}/glossary`);
    } catch (err) {
      notice(err.message, true);
      return;
    }
    drawGlossary(id);
  }

  function drawGlossary(id) {
    const { r, entries } = cards.get(id);
    const search = el("input", { type: "search", placeholder: `Search ${entries.length} terms`, value: r.query || "" });
    const list = el("ul");
    const draw = () => {
      r.query = search.value.trim().toLowerCase();
      const q = r.query;
      const hits = entries.filter((t) => !q || t.zh.includes(q) || t.en.toLowerCase().includes(q));
      list.replaceChildren(...hits.slice(0, 150).map((t) => term(id, t)));
      if (hits.length > 150) list.append(el("li", { className: "hint", textContent: `${hits.length - 150} more; search to narrow.` }));
    };
    search.addEventListener("input", draw);
    const zh = el("input", { placeholder: "Chinese", required: true, lang: "zh" });
    const en = el("input", { placeholder: "English", required: true });
    const add = el("form", { className: "add-term" }, zh, en, el("button", { className: "btn", type: "submit", textContent: "Add" }));
    add.addEventListener("submit", (e) => {
      e.preventDefault();
      edit(id, { zh: zh.value, en: en.value });
      zh.value = en.value = "";
    });
    r.gloss.replaceChildren(search, list, add);
    draw();
  }

  function term(id, t) {
    const li = el("li", { className: "term" });
    const show = () => {
      const meta = [t.contextual ? "also an ordinary word" : t.category, t.status === "confirmed" ? "set by you" : t.status === "seed" ? "starting list" : null, t.freq ? `×${t.freq}` : null, t.accept?.length ? `also: ${t.accept.join(", ")}` : null];
      li.replaceChildren(
        el("button", { type: "button", className: "term-row" },
          el("span", { className: "zh", lang: "zh", textContent: t.zh }),
          el("span", { className: "en", textContent: t.en }),
          el("small", { textContent: meta.filter(Boolean).join(" · ") + (t.note ? ` — ${t.note}` : "") })));
      li.firstChild.addEventListener("click", open);
    };
    const open = () => {
      const en = el("input", { value: t.en, required: true });
      const note = el("input", { value: t.note || "", placeholder: "Note for the translator (optional)" });
      const accept = el("input", { value: (t.accept || []).join(", "), placeholder: "Also accept, e.g. pence (optional)" });
      const contextual = el("input", { type: "checkbox", checked: !!t.contextual });
      const form = el("form", { className: "term-edit" },
        el("span", { className: "zh", lang: "zh", textContent: t.zh }),
        el("label", {}, "English", en), el("label", {}, "Note", note), el("label", {}, "Also accept", accept),
        el("label", { className: "check" }, contextual, " Also an ordinary word: use this English only for the name or title"),
        el("small", { className: "hint", textContent: "Plurals and other grammatical forms already count. Also accept: other words the check should count as this one, separated by commas." }),
        el("div", { className: "actions" },
          el("button", { className: "btn primary", type: "submit", textContent: "Save" }),
          el("button", { className: "btn", type: "button", textContent: "Not a term", onclick: () => edit(id, { zh: t.zh, reject: true }) }),
          el("button", { className: "btn", type: "button", textContent: "Cancel", onclick: show })));
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        t.en = en.value.trim();
        t.note = note.value.trim();
        t.status = "confirmed";
        t.accept = accept.value.split(",").map((a) => a.trim()).filter(Boolean);
        t.contextual = contextual.checked;
        edit(id, { zh: t.zh, en: t.en, note: t.note, accept: t.accept, contextual: t.contextual });
        show();
      });
      li.replaceChildren(form);
      en.focus();
    };
    show();
    return li;
  }

  async function edit(id, body) {
    try {
      await call(`/projects/${id}/glossary`, "POST", body);
      notice(body.reject ? `${body.zh} will no longer be treated as a term.` : `${body.zh} = ${body.en} saved.`);
      if (body.reject) {
        const card = cards.get(id);
        card.entries = card.entries.filter((t) => t.zh !== body.zh);
        drawGlossary(id);
      }
      refresh();
    } catch (err) {
      notice(err.message, true);
    }
  }

  // ---------------------------------------------------------------- the page

  async function refresh() {
    clearTimeout(timer);
    try {
      const data = await call("/state");
      models = data.models;
      $("#worker-down").hidden = data.worker;
      const live = new Set(data.projects.map((p) => p.id));
      for (const [id, card] of cards) if (!live.has(id)) { card.root.remove(); cards.delete(id); }
      data.projects.forEach(update);

      const sel = $("#new-book");
      const chosen = sel.value;
      sel.replaceChildren(...data.books.map((b) => el("option", { value: b.id, textContent: b.title })));
      if (chosen) sel.value = chosen;
      if (!$("#new-model").options.length) {
        $("#new-model").replaceChildren(...modelSelect().children);
        $("#new-model").value = Object.keys(models)[0];
      }
      $("#new").hidden = !data.books.length;
      $("#no-books").hidden = !!data.books.length || !!data.projects.length;
    } catch (err) {
      notice(err.message, true);
    }
    if (document.visibilityState === "visible") timer = setTimeout(refresh, POLL);
  }

  $("#new-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const target = $("#new-target").value;
    try {
      await call("/projects", "POST", {
        book_id: $("#new-book").value, model: $("#new-model").value, target: target ? Number(target) : null,
        polish: $("#new-polish").checked, review: $("#new-review").checked,
      });
      $("#new-target").value = "";
      notice("Started. The first chapters take a few minutes; the English book then appears in your library.");
      refresh();
    } catch (err) {
      notice(err.message, true);
    }
  });

  document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && refresh());
  refresh();
})();
