(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const COLORS = ["#7a5a2f", "#4e6151", "#5b4a6b", "#7b3f3f", "#3f5a73", "#6b5d3a"];
  let refreshTimer;
  let offlineData = false; // the listing came from the service worker's saved copy

  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/books/sw.js", { scope: "/books" }).catch(() => {});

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

  // An audiobook started partway through (in the reader) is finished once its last chapter is.
  const audioDone = (a) => a.ready.length === a.total || (a.from > 0 && a.left === 0);

  function audioLine(a) {
    if (audioDone(a)) return "Audio ready";
    if (!a.requested) return a.percent ? `Audio ${a.percent}% · stopped` : "";
    if (a.working) return `Narrating · ${a.percent}%`;
    return a.percent ? `Audio ${a.percent}%` : "Audio queued";
  }

  const narrating = (a) => a.requested && !audioDone(a);

  function cover(b) {
    if (b.cover) return el("div", { className: "cover" }, el("img", { src: b.cover, alt: "" }));
    let hash = 0;
    for (const c of b.id) hash = (hash * 31 + c.charCodeAt(0)) >>> 0;
    const div = el("div", { className: "cover" }, el("div", { className: "placeholder" }, el("b", { textContent: b.title }), el("span", { textContent: b.author })));
    div.style.background = COLORS[hash % COLORS.length];
    return div;
  }

  // ---------- offline copies ----------
  // A saved book is a "book-<id>" cache holding its reader page, details, chapters and images,
  // plus a note of the revision saved. The service worker (sw.js) serves them offline.

  const canSave = "caches" in window && "serviceWorker" in navigator;
  const cacheName = (id) => `book-${id}`;
  const noteUrl = (id) => `/books/offline/${id}.json`;
  const saved = new Map(); // id -> {rev, saved}
  const saving = new Set();

  async function loadSaved() {
    saved.clear();
    if (!canSave) return;
    for (const key of await caches.keys()) {
      if (!key.startsWith("book-")) continue;
      const note = await (await caches.open(key)).match(noteUrl(key.slice(5)));
      if (note) saved.set(key.slice(5), await note.json());
    }
  }

  async function saveOffline(b, quiet = false) {
    if (saving.has(b.id)) return;
    saving.add(b.id);
    const say = (text, err) => (!quiet || err) && notice(text, err);
    const name = `“${b.title}”`;
    try {
      navigator.storage && navigator.storage.persist && navigator.storage.persist().catch(() => {});
      const cache = await caches.open(cacheName(b.id));
      const get = async (url) => {
        const r = await fetch(url, { cache: "no-store" });
        if (!r.ok) throw new Error(`the server returned ${r.status}`);
        return r;
      };
      const book = await (await get(`/books/api/${b.id}`)).json();
      const keep = new Set([`/books/read/${b.id}`, `/books/api/${b.id}`]);
      await cache.put(`/books/read/${b.id}`, await get(`/books/read/${b.id}`));
      await cache.put(`/books/api/${b.id}`, new Response(JSON.stringify(book), { headers: { "Content-Type": "application/json" } }));
      const images = new Set(book.cover ? [book.cover] : []);
      const chapters = book.chapters.map((_, n) => `/books/api/${b.id}/chapter/${n}?v=${book.rev}`);
      let done = 0;
      const next = chapters.entries();
      const work = async () => {
        for (const [, url] of next) {
          keep.add(url);
          const r = await get(url);
          const doc = new DOMParser().parseFromString(await r.clone().text(), "text/html");
          doc.querySelectorAll("img[src]").forEach((img) => images.add(img.getAttribute("src")));
          await cache.put(url, r);
          say(`Saving ${name} for offline reading · ${++done} of ${chapters.length} chapters`);
        }
      };
      await Promise.all([work(), work(), work(), work()]);
      for (const url of images) {
        keep.add(url);
        if (!(await cache.match(url))) await cache.put(url, await get(url));
      }
      // Chapters and images of an earlier revision.
      for (const req of await cache.keys()) {
        const u = new URL(req.url);
        if (!keep.has(u.pathname + u.search)) await cache.delete(req);
      }
      const note = { rev: book.rev, saved: Date.now() };
      await cache.put(noteUrl(b.id), new Response(JSON.stringify(note), { headers: { "Content-Type": "application/json" } }));
      saved.set(b.id, note);
      say(`${name} is saved for offline reading.`);
    } catch (err) {
      if (!saved.has(b.id)) await caches.delete(cacheName(b.id));
      say(`Couldn't save ${name} for offline reading: ${(err && err.message) || err}`, true);
    } finally {
      saving.delete(b.id);
    }
  }

  async function removeOffline(id) {
    saved.delete(id);
    if (canSave) await caches.delete(cacheName(id));
  }

  // Keep saved copies current: pick up updated books and drop ones deleted elsewhere.
  async function refreshSaved(books) {
    const ids = new Set(books.map((b) => b.id));
    for (const id of [...saved.keys()]) if (!ids.has(id)) await removeOffline(id);
    for (const b of books) {
      if (saved.has(b.id) && saved.get(b.id).rev !== b.rev) await saveOffline(b, true);
    }
  }

  function card(b) {
    const pct = Math.floor(b.percent);
    const progress = b.percent >= 99.5 ? "Finished" : b.opened ? `${pct}%` : "New";
    const bar = el("div", { className: "bar" }, el("i"));
    bar.firstChild.style.width = `${b.percent}%`;
    const isSaved = saved.has(b.id);
    const link = el("a", { href: `/books/read/${b.id}` },
      cover(b),
      el("div", { className: "title", textContent: b.title }),
      el("div", { className: "author", textContent: b.author }),
      bar,
      el("div", { className: "meta" }, el("span", { textContent: progress }), el("span", { textContent: audioLine(b.audio) })),
    );

    if (isSaved) link.querySelector(".cover").append(el("span", { className: "offline-badge", textContent: "Offline" }));
    const box = el("div", { className: "book" }, link);
    if (offlineData && !isSaved) {
      box.classList.add("unavailable");
      link.addEventListener("click", (e) => {
        e.preventDefault();
        notice(`“${b.title}” isn't saved for offline reading.`);
      });
    }

    const mp3Ready = b.audio.percent > 0;
    const del = el("button", { className: "danger", textContent: "Delete" });
    del.addEventListener("click", async () => {
      if (!confirm(`Delete “${b.title}” and its audio?`)) return;
      await fetch(`/books/api/${b.id}`, { method: "DELETE" });
      await removeOffline(b.id);
      load();
    });
    let offline = null;
    if (canSave) {
      offline = el("button", { textContent: isSaved ? "Remove offline copy" : "Save for offline reading" });
      offline.addEventListener("click", async () => {
        menu.open = false;
        if (isSaved) {
          await removeOffline(b.id);
          notice(`Removed the offline copy of “${b.title}”.`);
        } else {
          await saveOffline(b);
        }
        load();
      });
    }
    // Narration only runs when asked for (here, or by pressing listen in the reader). A new
    // audiobook starts by choosing its narrator, and switching narrator later narrates it again.
    const started = b.audio.percent > 0 || b.audio.requested;
    const postNarrate = (body) => fetch(`/books/api/${b.id}/narrate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const chooseVoice = async () => {
      menu.open = false;
      let voice;
      try {
        voice = await VoicePicker.pick({ title: b.title, current: b.audio.voice, hasAudio: b.audio.percent > 0 });
      } catch (err) {
        notice(err.message, true);
        return;
      }
      if (!voice || (started && voice === b.audio.voice)) return;
      await postNarrate({ on: true, voice });
      load();
    };
    let narrate = null;
    if (!audioDone(b.audio)) {
      narrate = el("button", {
        textContent: b.audio.requested ? "Stop making audiobook" : b.audio.percent ? "Resume making audiobook" : "Make audiobook…",
      });
      narrate.addEventListener("click", async () => {
        if (!started) return chooseVoice();
        await postNarrate({ on: !b.audio.requested });
        load();
      });
    }
    let narrator = null;
    if (started) {
      narrator = el("button", { textContent: `Narrator: ${b.audio.voice_name} · change…` });
      narrator.addEventListener("click", chooseVoice);
    }
    // Imported stories can pick up chapters posted since. Royal Road and SpaceBattles turn this
    // server away, so for those the reader opens the story and uses the bookmarklet there.
    let update = null;
    if (b.update) {
      update = el("button", { textContent: "Check for new chapters" });
      update.addEventListener("click", async () => {
        menu.open = false;
        if (b.update === "browser") {
          window.open(b.source, "_blank", "noopener");
          notice(`Use the Import to Library bookmark on the story's page on ${new URL(b.source).hostname} to add its new chapters.`);
          return;
        }
        const r = await fetch(`/books/api/${b.id}/update`, { method: "POST" });
        if (!r.ok) {
          const detail = await r.json().catch(() => ({}));
          notice(detail.detail || `Couldn't check for new chapters (${r.status})`, true);
          return;
        }
        notice("");
        loadImports();
      });
    }
    const menu = el("details", { className: "more" },
      el("summary", { textContent: "⋯", title: "More" }),
      el("ul", {},
        el("li", {}, el("a", { href: `/books/api/${b.id}/download.epub`, download: "", textContent: "Download EPUB" })),
        el("li", {}, el("a", {
          href: `/books/api/${b.id}/download.mp3`,
          download: "",
          className: mp3Ready ? "" : "off",
          textContent: b.audio.percent >= 100 || !mp3Ready ? "Download audiobook (MP3)" : `Download audio so far (${b.audio.percent}%)`,
        })),
        el("li", {}, el("a", {
          href: `/books/api/${b.id}/download-chapters.zip`,
          download: "",
          className: mp3Ready ? "" : "off",
          textContent: "Download audiobook as separate chapters (ZIP)",
        })),
        offline && el("li", {}, offline),
        update && el("li", {}, update),
        narrate && el("li", {}, narrate),
        narrator && el("li", {}, narrator),
        el("li", {}, del),
      ),
    );
    // The list hangs right-aligned under the button; on a narrow screen the left column's
    // would run off the left edge, so slide it back on screen.
    menu.addEventListener("toggle", () => {
      if (!menu.open) return;
      const list = menu.querySelector("ul");
      list.style.right = "";
      const { left, right } = list.getBoundingClientRect();
      const margin = 8;
      if (left < margin) list.style.right = `${left - margin}px`;
      else if (right > innerWidth - margin) list.style.right = `${right - innerWidth + margin}px`;
    });
    box.append(menu);
    return box;
  }

  async function load() {
    clearTimeout(refreshTimer);
    let r;
    try {
      r = await fetch("/books/api/library");
    } catch {
      notice("You're offline, and this device has no saved copy of your library yet.", true);
      return;
    }
    if (r.status === 401) return location.reload();
    const books = await r.json();
    offlineData = r.headers.get("X-Offline") === "1";
    await loadSaved().catch(() => {});
    // Most recently read first, then newest uploads.
    books.sort((a, b) => Math.max(b.opened, b.added) - Math.max(a.opened, a.added));
    const openMenus = new Set([...document.querySelectorAll(".more[open]")].map((d) => d.dataset.id));
    const grid = $("#books");
    grid.textContent = "";
    for (const b of books) {
      const c = card(b);
      c.querySelector(".more").dataset.id = b.id;
      if (openMenus.has(b.id)) c.querySelector(".more").open = true;
      grid.append(c);
    }
    $("#empty").hidden = books.length > 0;
    document.body.classList.toggle("offline", offlineData);
    if (offlineData) {
      notice(saved.size ? "You're offline. Books saved for offline reading still open." : "You're offline. No books are saved for offline reading on this device.");
      return;
    }
    if (books.some((b) => narrating(b.audio))) refreshTimer = setTimeout(load, 15000);
    refreshSaved(books).catch(() => {});
  }

  addEventListener("online", () => {
    notice("");
    load();
    loadImports();
  });
  addEventListener("offline", () => load());

  // A different reader on this device shouldn't find this one's books saved on it.
  $("#switch-user").addEventListener("click", async (e) => {
    e.preventDefault();
    if (canSave) {
      for (const key of await caches.keys()) if (key.startsWith("book-") || key === "library") await caches.delete(key);
    }
    try {
      for (const key of Object.keys(localStorage)) if (key.startsWith("progress-")) localStorage.removeItem(key);
    } catch {}
    location.href = e.target.href;
  });

  document.addEventListener("click", (e) => {
    document.querySelectorAll(".more[open]").forEach((d) => {
      if (!d.contains(e.target)) d.open = false;
    });
  });

  // Several books can be picked at once. Each is tried in turn whatever happened to the one before,
  // shows up on the shelf as it lands, and the summary says what was added, what was already
  // there, and what couldn't be added and why.
  $("#file").addEventListener("change", async (e) => {
    const files = [...e.target.files];
    e.target.value = "";
    if (!files.length) return;
    const added = [];
    const already = [];
    const failed = [];
    for (const [i, file] of files.entries()) {
      notice(`Uploading ${file.name}${files.length > 1 ? ` (${i + 1} of ${files.length})` : ""}…`);
      try {
        const r = await fetch("/books/api/upload", { method: "POST", body: file });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) {
          failed.push(`${file.name}: ${data.detail || (r.status === 413 ? "it's too large to upload." : `upload failed (${r.status}).`)}`);
          continue;
        }
        (data.existing ? already : added).push(`“${data.title}”`);
        if (!data.existing) load();
      } catch {
        failed.push(`${file.name}: the upload didn't reach the server. Check the connection and try again.`);
      }
    }
    const list = (names) => (names.length > 3 ? `${names.length} books` : names.join(", "));
    const lines = [];
    if (added.length) lines.push(`Added ${list(added)}. Choose Make audiobook in a book's ⋯ menu to narrate it.`);
    if (already.length) lines.push(`${list(already)} ${already.length === 1 ? "was" : "were"} already in your library.`);
    if (failed.length) lines.push(`Couldn't add ${failed.length === 1 ? "one file" : `${failed.length} files`}:`, ...failed);
    notice(lines.join("\n"), failed.length > 0);
    load();
  });

  // Imports from a story link run on the server; poll while any are going.
  let importsTimer;
  const finished = new Set();

  function importLine(j) {
    const name = j.title ? `“${j.title}”` : j.url;
    if (j.update) {
      const chapters = (n) => `${n} new chapter${n === 1 ? "" : "s"}`;
      if (j.status === "queued") return `Waiting to update ${name}`;
      if (j.status === "running") return j.total ? `Updating ${name} · ${j.done} of ${chapters(j.total)}` : `Checking ${name} for new chapters…`;
      if (j.status === "done") return j.new ? `Added ${chapters(j.new)} to ${name}.` : `No new chapters in ${name}.`;
      return `Couldn't update ${name}: ${j.error}`;
    }
    if (j.status === "queued") return `Waiting to import ${name}`;
    if (j.status === "running") return j.total ? `Importing ${name} · ${j.done} of ${j.total} chapters` : `Importing ${name}…`;
    if (j.status === "done") return `Added ${name}.`;
    return `Couldn't import ${name}: ${j.error}`;
  }

  async function loadImports() {
    clearTimeout(importsTimer);
    const r = await fetch("/books/api/imports").catch(() => null);
    if (!r || !r.ok) return;
    const jobs = await r.json();
    const list = $("#imports");
    list.textContent = "";
    let reload = false;
    for (const j of jobs) {
      const li = el("li", { className: j.status === "error" ? "err" : "" }, el("span", { className: "what", textContent: importLine(j) }));
      if (j.status === "running" && j.total) {
        const bar = el("div", { className: "bar" }, el("i"));
        bar.firstChild.style.width = `${(j.done / j.total) * 100}%`;
        li.append(bar);
      }
      if (j.status === "done" || j.status === "error") {
        const x = el("button", { className: "dismiss", textContent: "×", title: "Dismiss", ariaLabel: "Dismiss" });
        x.addEventListener("click", async () => {
          await fetch(`/books/api/imports/${j.id}`, { method: "DELETE" });
          loadImports();
        });
        li.append(x);
      }
      if (j.status === "done" && !finished.has(j.id)) {
        finished.add(j.id);
        reload = true;
      }
      list.append(li);
    }
    list.hidden = jobs.length === 0;
    if (reload) load();
    if (jobs.some((j) => j.status === "queued" || j.status === "running")) importsTimer = setTimeout(loadImports, 3000);
  }

  $("#link-toggle").addEventListener("click", () => {
    const panel = $("#link-panel");
    panel.hidden = !panel.hidden;
    $("#link-toggle").setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) $("#link-url").focus();
  });

  // The "Import to Library" bookmarklet, for Royal Road and the forums, which block this server but
  // not the reader's browser. The server's parsers say which pages they need, and the browser
  // fetches them here, a second apart, and sends them to /books/bookmarklet. No popup: iOS Safari
  // blocks those even from a tap on the page. If the site's CSP won't let the page talk to the
  // library, a plain link opens /books/receive, which passes the pages on instead (receive.js).
  // Self-contained, since it's serialized into the link. `key` can only import (store.import_key).
  function grab(origin, key) {
    const sites = /(^|\.)(royalroad\.com|spacebattles\.com|sufficientvelocity\.com|questionablequesting\.com)$/;
    if (!sites.test(location.hostname)) {
      alert("Import to Library: open a story on Royal Road, SpaceBattles, Sufficient Velocity or Questionable Questing first.");
      return;
    }
    // Styled from script, since the site's CSP may bar style sheets. Removing the box cancels.
    const id = "import-to-library";
    const old = document.getElementById(id);
    if (old) old.remove();
    const make = (tag, css, text) => {
      const e = document.createElement(tag);
      e.style.cssText = "all:initial;box-sizing:border-box;font:16px/1.4 system-ui,sans-serif;color:#222;" + css;
      if (text) e.textContent = text;
      return e;
    };
    const pill = "display:flex;align-items:center;min-height:44px;padding:0 16px;border-radius:8px;font-weight:600;cursor:pointer;";
    const box = make("div", "position:fixed;z-index:2147483647;top:12px;left:12px;right:12px;max-width:480px;margin:0 auto;display:flex;flex-direction:column;gap:12px;padding:16px;border-radius:12px;background:#fff;box-shadow:0 4px 24px rgba(0,0,0,.45)");
    box.id = id;
    const status = make("div", "display:block;overflow-wrap:anywhere");
    const row = make("div", "display:flex;gap:8px");
    const close = make("button", pill + "background:#eee", "Cancel");
    close.type = "button";
    close.addEventListener("click", () => box.remove());
    row.append(close);
    box.append(status, row);
    document.body.append(box);
    const show = (text) => { status.textContent = text; };
    const finish = (text) => { show(text); close.textContent = "Close"; };

    const wait = (ms) => new Promise((r) => setTimeout(r, Math.max(0, ms))); // very negative delays wrap to weeks
    // The parsers don't need scripts and the like, except Royal Road's chapter list and story details.
    const trim = (html) => {
      const doc = new DOMParser().parseFromString(html, "text/html");
      for (const el of doc.querySelectorAll("script, noscript, svg, iframe, link, template")) {
        if (el.type !== "application/ld+json" && !/window\.chapters\s*=/.test(el.textContent)) el.remove();
      }
      return doc.documentElement.outerHTML;
    };
    let last = 0;
    const get = async (url) => {
      await wait(last + 1000 - Date.now());
      last = Date.now();
      // Always this site: the server's link may name another of its hostnames (www. or not).
      const u = new URL(url);
      const r = await fetch(u.pathname + u.search, { credentials: "include" });
      if (!r.ok) throw new Error(`${location.hostname} returned an error (${r.status}).`);
      return trim(await r.text());
    };
    // The pages by URL, or null if cancelled.
    const collect = async (urls, progress) => {
      const pages = {};
      for (const [i, url] of urls.entries()) {
        if (!box.isConnected) return null;
        progress(i, urls.length);
        // Once more if the connection dropped, as when a phone sleeps; not if the site said no.
        pages[url] = await get(url).catch((err) => {
          if (err instanceof TypeError) return get(url);
          throw err;
        });
      }
      return box.isConnected ? pages : null;
    };
    const fetching = (i, n) => show(`Fetching page ${i + 1} of ${n}. Keep this page open.`);

    // Sent as plain text, which needs no CORS preflight.
    const post = async (body) => {
      const r = await fetch(origin + "/books/bookmarklet", { method: "POST", credentials: "omit", body: JSON.stringify({ key, ...body }) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.detail || `The library returned an error (${r.status}).`);
      return data;
    };

    const viaTab = () => {
      show("This site won't let the bookmark reach your library directly. Tap Continue, and come back to this tab if the import stalls.");
      const link = make("a", pill + "background:#1f5fae;color:#fff", "Continue");
      link.href = origin + "/books/receive";
      link.target = "_blank";
      link.rel = "opener";
      row.prepend(link);
      let busy = false;
      addEventListener("message", async (e) => {
        if (e.origin !== origin || !e.source || !box.isConnected) return;
        const send = (msg) => e.source.postMessage(msg, origin);
        if (e.data === "ready") return send({ type: "start", url: location.href });
        if (!e.data || e.data.type !== "need" || busy) return;
        busy = true;
        try {
          const pages = await collect(e.data.urls, (done, total) => {
            fetching(done, total);
            send({ type: "progress", done, total });
          });
          if (!pages) return send({ type: "error", message: "Cancelled." });
          send({ type: "pages", pages });
          show("Sent to the other tab.");
        } catch (err) {
          send({ type: "error", message: String((err && err.message) || err) });
        } finally {
          busy = false;
        }
      });
    };

    const run = async () => {
      show("Looking at the story…");
      let data;
      try {
        data = await post({ url: location.href });
      } catch (err) {
        if (err instanceof TypeError) return viaTab(); // refused before it left the browser
        throw err;
      }
      while (data.need) {
        const pages = await collect(data.need, fetching);
        if (!pages) return;
        show("Sending the pages to your library…");
        data = await post({ session: data.session, pages }).catch((err) => {
          throw err instanceof TypeError ? new Error("lost contact with the library. Try the bookmark again.") : err;
        });
      }
      show("Building the book…");
      for (let failed = 0; box.isConnected; ) {
        const { job } = await post({ job: data.id }).catch((err) => {
          if (++failed > 5) throw new Error("lost contact with the library. The book may still arrive there.");
          return { job: { status: "running" } };
        });
        if (!job) return finish("Finished. Check your library.");
        if (job.status === "error") throw new Error(job.error);
        if (job.status === "done") {
          if (!job.update) return finish(`Added “${job.title}” to your library.`);
          return finish(job.new ? `Added ${job.new} new chapter${job.new === 1 ? "" : "s"} to “${job.title}”.` : `“${job.title}” has no new chapters.`);
        }
        await wait(2000);
      }
    };
    // Keep the phone awake where that's allowed: asleep, it stops fetching.
    if (navigator.wakeLock) navigator.wakeLock.request("screen").catch(() => {});
    run().catch((err) => finish(`Couldn't import: ${(err && err.message) || err}`));
  }

  const bookmarklet = "javascript:" + encodeURIComponent(`(${grab})(${JSON.stringify(location.origin)},${JSON.stringify($("#bookmarklet").dataset.key)})`);
  $("#bookmarklet").href = bookmarklet;
  $("#bookmarklet").addEventListener("click", (e) => {
    e.preventDefault();
    notice("Drag that link to your bookmarks bar, then use it on a story's page.");
  });
  $("#bookmarklet-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(bookmarklet);
      notice("Copied. Add a bookmark, paste this as its address, and use it on a story's page.");
    } catch {
      notice("Couldn't copy. Drag the Import to Library link to your bookmarks instead.", true);
    }
  });

  $("#link-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#link-url");
    const r = await fetch("/books/api/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: input.value }),
    });
    if (!r.ok) {
      const detail = await r.json().catch(() => ({}));
      notice(detail.detail || `Import failed (${r.status})`, true);
      return;
    }
    notice("");
    input.value = "";
    loadImports();
  });

  load();
  // Books already finished before this page loaded are in the library; don't reload for them.
  fetch("/books/api/imports").then((r) => (r.ok ? r.json() : [])).then((jobs) => {
    for (const j of jobs) if (j.status === "done") finished.add(j.id);
    loadImports();
  }).catch(() => {});
})();
