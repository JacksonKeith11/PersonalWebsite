// The taste test (/books/translate/taste/<project>): two versions of a passage, unlabelled, and the
// reader picks one. Which is which comes from the server only once every pair is judged.
(() => {
  "use strict";

  const root = document.querySelector("#taste");
  const note = document.querySelector("#notice");
  const API = `/books/translate/api/projects/${root.dataset.project}/taste`;
  const POLL = 5000;
  let timer;
  let shown = ""; // what is on screen, so a poll doesn't wipe a reason being typed
  let busy = false;

  function el(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children.filter((c) => c != null));
    return node;
  }

  function notice(text) {
    note.hidden = !text;
    note.textContent = text || "";
    note.classList.toggle("err", !!text);
  }

  async function call(body) {
    const r = await fetch(API, {
      method: body ? "POST" : "GET",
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

  async function send(body) {
    if (busy) return;
    busy = true;
    clearTimeout(timer);
    try {
      draw(await call(body));
      notice("");
    } catch (err) {
      notice(err.message);
      timer = setTimeout(refresh, POLL);
    }
    busy = false;
  }

  async function refresh() {
    clearTimeout(timer);
    if (busy) return;
    try {
      const data = await call();
      if (!busy) draw(data);
    } catch (err) {
      notice(err.message);
      timer = setTimeout(refresh, POLL * 3);
    }
  }

  // *asterisks* are italics, as in the book
  function paragraph(text) {
    const p = el("p");
    text.split(/\*(\S(?:[^*]*?\S)?)\*/).forEach((part, i) => part && p.append(i % 2 ? el("em", { textContent: part }) : part));
    return p;
  }

  const button = (text, onclick, className = "btn") => el("button", { type: "button", className, textContent: text, onclick });

  function draw(d) {
    clearTimeout(timer);
    if (d.making && document.visibilityState === "visible") timer = setTimeout(refresh, POLL);
    const next = d.pairs.find((p) => !p.pick);
    const view = next ? `pair ${next.id}` : JSON.stringify(d);
    const count = `${d.pairs.filter((p) => p.pick).length + 1} of ${d.expected}`;
    if (view === shown) {
      const c = root.querySelector(".count");
      if (next && c) c.textContent = count;
      return;
    }
    shown = view;
    root.replaceChildren(...(next ? compare(d, next, count) : d.making ? waiting(d) : d.results ? results(d) : intro(d)));
    if (next) window.scrollTo(0, 0);
  }

  function intro(d) {
    return [
      d.error ? el("p", { className: "notice err", textContent: d.error }) : null,
      el("p", { className: "intro", textContent: `Read ${d.round} short passages from ${d.title}, each in two versions, and pick the one you'd rather read. You won't be told which is which until the end.` }),
      el("p", { className: "intro", textContent: "One version stays close to the Chinese, and the other puts natural English first. New chapters use the more natural style unless your picks clearly favor the other. Your picks and reasons also show the translator what you like." }),
      el("div", { className: "actions" }, button("Start", () => send({ more: true }), "btn primary")),
      el("p", { className: "hint", textContent: "The passages come from chapters you've already read, or from the first ten if you've only just begun. Writing them takes a few minutes and about as much of the plan as three or four chapters. It pauses the translation meanwhile." }),
    ].filter(Boolean);
  }

  function undo(d) {
    const last = d.pairs.filter((p) => p.pick).pop();
    return last ? button("Undo last pick", () => send({ undo: last.id }), "link") : null;
  }

  function waiting(d) {
    const s = d.stuck;
    const until = s?.waiting_until && new Date(s.waiting_until * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
    return [
      el("p", { className: "state", textContent: d.pairs.length ? "Writing the next passage…" : "Writing the first passage…" }),
      el("p", { className: "hint", textContent: s?.state === "waiting" ? s.error ? `Claude can't be reached. It tries again at about ${until}.` : `The plan's usage limit is reached. It carries on by itself at about ${until}.`
        : s ? `Stopped: ${s.error || "something went wrong"}`
        : "Usually under a minute. If a chapter is being translated, that finishes first. You can leave and come back." }),
      undo(d),
    ].filter(Boolean);
  }

  function compare(d, p, count) {
    const why = el("input", { maxLength: 200, placeholder: "Why? (optional) e.g. the joke lands better", "ariaLabel": "Why (optional)" });
    const pick = (choice) => send({ id: p.id, pick: choice, why: why.value });
    const version = (name) => el("section", { className: "version" }, el("h2", { textContent: name.toUpperCase() }), ...p[name].map(paragraph));
    return [
      el("p", { className: "where" }, el("span", { className: "count", textContent: count }), ` · ${p.label}`),
      el("div", { className: "versions" }, version("a"), version("b")),
      why,
      el("div", { className: "choose" },
        button("A", () => pick("a"), "btn primary"), button("About the same", () => pick("same")), button("B", () => pick("b"), "btn primary")),
      undo(d),
    ].filter(Boolean);
  }

  function results(d) {
    const r = d.results;
    const settled = r.winner ? `You prefer ${r.winner === "Closer to the Chinese" ? "English closer to the Chinese" : "more natural English"}.`
      : `Too close to call. ${d.round} more passages may settle it.`;
    const name = (p) => p.pick.pick === "same" ? "about the same" : p[`${p.pick.pick}_is`];
    return [
      d.error ? el("p", { className: "notice err", textContent: d.error }) : null,
      el("section", { className: "card" },
        el("h2", { textContent: settled }),
        el("p", { className: "count", textContent: Object.entries(r.counts).map(([k, n]) => `${k}: ${n}`).join(" · ") + (r.same ? ` · About the same: ${r.same}` : "") })),
      el("p", { className: "intro", textContent: `New chapters use this style: ${r.using.toLowerCase().replace("chinese", "Chinese").replace("english", "English")}. They also follow your picks and reasons. Finished chapters stay as they are.` }),
      el("div", { className: "actions" }, button(`Compare ${d.round} more`, () => send({ more: true }), "btn primary"),
        button("Forget my picks", () => confirm("Forget these picks? The translator stops following them.") && send({ forget: true }))),
      el("details", {}, el("summary", { textContent: "What you picked" }),
        ...d.pairs.map((p) => el("details", { className: "picked" },
          el("summary", {}, `${p.label}: `, el("b", { textContent: name(p) }), p.pick.why ? ` (${p.pick.why})` : ""),
          el("div", { className: "versions" }, ...["a", "b"].map((v) => el("section", { className: "version" },
            el("h2", { textContent: p[`${v}_is`] }), ...p[v].map(paragraph))))))),
    ].filter(Boolean);
  }

  document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && refresh());
  refresh();
})();
