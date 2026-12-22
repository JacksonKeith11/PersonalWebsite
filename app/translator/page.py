from html import escape

from ..books.pages import ASSET_VERSION, FONTS, HEAD, NAV, STYLE


def _page(title: str, body: str, script: str = "") -> str:
    js = f'<script src="/static/books/{script}?v={ASSET_VERSION}"></script>' if script else ""
    return f"""<!doctype html>
<html lang="en">
<head>
  {HEAD}
  <title>{escape(title)}</title>
  {FONTS}
  <link rel="stylesheet" href="{STYLE}">
  <link rel="stylesheet" href="/static/books/library.css?v={ASSET_VERSION}">
  <link rel="stylesheet" href="/static/books/translate.css?v={ASSET_VERSION}">
</head>
<body>
  <main class="paper library translate">
    {NAV}
    {body}
  </main>
  {js}
</body>
</html>
"""


def render(user: str) -> str:
    return _page("Translate", f"""<div class="lib-head">
      <h1 class="page-title">Translate</h1>
      <span class="who">{escape(user)} · <a href="/books">Library</a></span>
    </div>
    <p class="intro">Chinese web novels into English, a few chapters at a time, on the site owner's Claude plan.
      The English book appears in your library and grows as chapters are done. It is tuned for
      Lord of the Mysteries.</p>
    <p id="worker-down" class="notice err" hidden>The translator service isn't running on the server, so nothing will move until it is started.</p>
    <p id="notice" class="notice" hidden></p>
    <div id="projects"></div>
    <section id="new" class="card new" hidden>
      <h2>New translation</h2>
      <form id="new-form">
        <label>Book <select id="new-book" required></select></label>
        <label>Model <select id="new-model"></select></label>
        <label>Stop after chapter <input id="new-target" type="number" min="1" inputmode="numeric"
          placeholder="whole book"></label>
        <label class="check"><input id="new-polish" type="checkbox" checked> Polish the English</label>
        <label class="check"><input id="new-review" type="checkbox" checked> Check each chapter's meaning</label>
        <button class="btn primary" type="submit">Start</button>
      </form>
      <p class="hint">Polishing edits each chapter to read like a novel. Checking the meaning then compares it with
        the Chinese and fixes what's wrong, so leave it on if you polish. Together they add about four to seven
        requests per chapter, and you can change them later under Settings.</p>
      <p class="hint">Each chapter uses part of the plan's usage. When a usage limit is reached the translator
        waits for it to reset and carries on by itself.</p>
    </section>
    <p id="no-books" class="empty" hidden>Add the Chinese EPUB to your library first, then come back here.</p>""",
                 script="translate.js")


def taste_test(user: str, pid: str) -> str:
    return _page("Taste test", f"""<div class="lib-head">
      <h1 class="page-title">Taste test</h1>
      <span class="who">{escape(user)} · <a href="/books/translate">Translate</a></span>
    </div>
    <p id="notice" class="notice" hidden></p>
    <div id="taste" data-project="{escape(pid)}"></div>""", script="taste.js")


def unavailable() -> str:
    return _page("Translate", """<h1 class="page-title">Translate</h1>
    <p class="notice">The translator is switched off: it needs SERIALS_PASSWORD set on the server, since every
      chapter spends the site owner's Claude plan.</p>""")
