// The narrator picker, shared by the library and the reader: every voice with a short sample to
// play, and a button to narrate with the one chosen. VoicePicker.pick resolves to a voice id, or
// null when the reader cancels.
(() => {
  "use strict";

  const LAST = "books-voice"; // the narrator last chosen on this device, offered first for new audiobooks

  function el(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children.filter((c) => c != null));
    return node;
  }

  function remember(id) {
    try {
      localStorage.setItem(LAST, id);
    } catch {}
  }

  function lastChosen() {
    try {
      return localStorage.getItem(LAST);
    } catch {
      return null;
    }
  }

  // current: the book's narrator. hasAudio: some of it is already narrated, so switching starts over.
  async function pick({ title = "", current = null, hasAudio = false } = {}) {
    const r = await fetch("/books/api/voices");
    if (r.status === 401) location.reload();
    if (!r.ok) throw new Error(`Couldn't load the narrators (${r.status})`);
    const { voices, default: fallback } = await r.json();
    const ids = voices.map((v) => v.id);
    let chosen = hasAudio ? current : [lastChosen(), current, fallback].find((id) => ids.includes(id));
    if (!ids.includes(chosen)) chosen = fallback;

    return new Promise((resolve) => {
      const player = new Audio();
      let playing = null;
      const go = el("button", { type: "button", className: "vp-go" });
      const warn = el("p", { className: "vp-warn", textContent: "Switching narrator throws away the audio made so far and narrates the book again." });
      const rows = new Map();

      function stopSample() {
        player.pause();
        if (playing) rows.get(playing).play.classList.remove("on");
        if (playing) rows.get(playing).play.textContent = "▶ Sample";
        playing = null;
      }

      function update() {
        const v = voices.find((x) => x.id === chosen);
        const same = hasAudio && chosen === current;
        go.textContent = same ? `Keep ${v.name}` : `Narrate with ${v.name}`;
        warn.hidden = !hasAudio || same;
        for (const [id, row] of rows) {
          row.li.classList.toggle("chosen", id === chosen);
          row.li.setAttribute("aria-checked", id === chosen ? "true" : "false");
        }
      }

      const list = el("ul", { className: "vp-list", role: "radiogroup" });
      for (const v of voices) {
        const play = el("button", {
          type: "button",
          className: "vp-play",
          textContent: v.sample ? "▶ Sample" : "Sample soon",
          disabled: !v.sample,
          title: v.sample ? `Hear ${v.name}` : "The narrator's sample hasn't been recorded yet",
        });
        const li = el("li", { role: "radio", tabIndex: 0 },
          el("span", { className: "vp-dot" }),
          el("span", { className: "vp-text" },
            el("b", { textContent: v.name + (v.id === current && hasAudio ? " (current)" : "") }),
            el("span", { textContent: `${v.accent} · ${v.about}` }),
          ),
          play,
        );
        const choose = () => {
          chosen = v.id;
          update();
        };
        li.addEventListener("click", choose);
        li.addEventListener("keydown", (e) => {
          if (e.key === " " || e.key === "Enter") {
            e.preventDefault();
            choose();
          }
        });
        play.addEventListener("click", (e) => {
          e.stopPropagation();
          choose();
          if (playing === v.id) return stopSample();
          stopSample();
          playing = v.id;
          play.classList.add("on");
          play.textContent = "■ Stop";
          player.src = v.sample;
          player.play().catch(stopSample);
        });
        rows.set(v.id, { li, play });
        list.append(li);
      }
      player.addEventListener("ended", stopSample);

      const cancel = el("button", { type: "button", className: "vp-cancel", textContent: "Cancel" });
      const dialog = el("dialog", { className: "voice-picker" },
        el("div", { className: "vp-head" },
          el("h2", { textContent: "Choose a narrator" }),
          title ? el("p", { textContent: title }) : null,
        ),
        list,
        warn,
        el("div", { className: "vp-foot" }, cancel, go),
      );

      function close(result) {
        stopSample();
        player.removeAttribute("src");
        if (dialog.open) dialog.close();
        dialog.remove();
        if (result) remember(result);
        resolve(result);
      }
      cancel.addEventListener("click", () => close(null));
      go.addEventListener("click", () => close(chosen));
      dialog.addEventListener("cancel", (e) => {
        e.preventDefault();
        close(null);
      });
      dialog.addEventListener("click", (e) => {
        if (e.target === dialog) close(null); // a click on the backdrop
      });

      update();
      document.body.append(dialog);
      dialog.showModal();
      rows.get(chosen).li.scrollIntoView({ block: "nearest" });
      rows.get(chosen).li.focus();
    });
  }

  window.VoicePicker = { pick };
})();
