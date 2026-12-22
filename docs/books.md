# Books: EPUB library, reader, importer and narration

Read this before changing `app/books/` or `app/static/books/`.

## What it does

`/books` is a private EPUB library and reader with optional audiobook narration.

- **Accounts:** no password. A reader picks a username (cookie `books_user`, path `/books`) and sees
  only books whose `book.json` `owner` matches. Anyone else's book is a 404, never a 403.
- **On disk:** `store.py`'s docstring is the authoritative map of `data/books/`. Each book is a
  12-hex-character id folder with `book.json`, the original `book.epub`, the chapter HTML/JSON,
  `progress.json`, the `audio/` folder, and a `narrate` flag file.
- **`epub.py`** parses uploads into reader markup. The chapter HTML is rebuilt from a whitelist of
  tags, so nothing from the EPUB's own HTML (scripts, styles, attributes) reaches the page. Only
  size and float are carried over from its CSS. Every spoken block gets `data-s="<segment>"`, with
  the matching text in `chapters/<n>.json`. Line breaks split a block (`_Chapter._emit`), since forum
  posts (SpaceBattles, SV, QQ) and some EPUBs have no paragraphs, only `<br>`s; without this a whole
  chapter was one segment, narrated and highlighted as one. A blank line starts a new paragraph; a
  single break starts a block with no gap above it (`.joined` on the one before), unless the line
  doesn't end a sentence (a hard-wrapped line, a poem), when the `<br>` stays inside the block.
- **`importer.py`** builds an EPUB from a Royal Road fiction or a SpaceBattles, SV or QQ thread
  (threadmarks via reader mode), then saves it like an upload. One import runs at a time, on a
  background thread, with requests a second apart. Jobs live in memory, so a restart drops
  unfinished ones.
- **The bookmarklet:** Royal Road and SpaceBattles block the server, so stories also come in
  through the "Import to Library" bookmarklet (`grab` in `library.js`). It runs on the story's own
  page, in a box it draws there. The server's parsers run on pages the reader's browser fetched:
  `importer.gather` replies with the URLs it still needs, and the browser fetches those and posts
  them to `/books/bookmarklet`, round after round. It opens no window, since iOS Safari blocks
  popups there even from a tap. Cookies don't cross sites, so the bookmark carries a key
  (`store.import_key`) that can only import; never put the username in it, since that opens the
  library and the site's scripts could read it. If the site's CSP stops the post, the box offers a
  plain link to `/books/receive` (`receive.js`), which relays between the two tabs; bookmarks saved
  before the key existed use that page too.
  **A change to `grab` reaches a reader only when they replace their bookmark**: tell them.
  `tools/books-bookmarklet-check.js --serve` runs imports on a made-up Royal Road page, in Chromium
  only; Safari has to be tried by hand.
- **Updating a book:** importing a story already in that reader's library updates the book in place
  ("Check for new chapters" in the ⋯ menu). Chapters it already has are copied from its EPUB.
  `rev` in `book.json` counts updates and versions every chapter, image and audio URL (`?v=<rev>`).
- **Translations:** `/books/translate` (`app/translator/`, see `docs/translator.md`) turns a Chinese
  book in the library into an English library book that grows as it's translated, through
  `epub.save` and `epub.update` from another container. The library shows a "Translate" link only
  to readers who also have the serials password.
- **`worker.py`** runs in the `tts` container and narrates with Kokoro, in each book's chosen
  narrator (`store.voice`, default `am_michael`). It only
  narrates books with a `narrate` file (made by "Make audiobook", or by pressing listen). The order
  is: the chapter someone pressed listen on (`priority.json`), the rest of that book, then other
  requested books newest first. "Make audiobook from this chapter to the end" in the reader's menu
  writes `narrate_from`, and the worker skips chapters before it (unless listen is pressed on one).
  It outlasts stopping, so resuming carries on from there; the audio status reports it as `from`,
  with `left` chapters still to do, and the menus treat `left == 0` as finished.
- **Narrators:** `store.VOICES` lists the voices on offer. "Make audiobook…" (library ⋯ menu or
  the reader's menu) opens the picker (`voices.js`, shared by both pages), with a sample of each to
  play; "Narrator: X · change…" switches later. The worker records the samples at startup
  (`data/books/voices/<voice>-<key>.mp3`, `key` hashing `SAMPLE_TEXT`, so changing the text
  re-records them); until then a row says "Sample soon". Pressing listen on a book with no
  audiobook uses the book's narrator (the default unless one was chosen) without asking, since the
  picker would break iOS's play-from-a-tap rule. The picker preselects the last voice chosen on
  that device (`localStorage` `books-voice`).
- **`pages.py`** renders the HTML shells (login, library, receive, reader) with `ASSET_VERSION` on
  every asset. The behavior is in `app/static/books/library.js` and `reader.js`.
- **Offline reading:** `sw.js` is a service worker served at `/books/sw.js` (not `/static`) so its
  scope covers `/books`. It's served with `pages.SHELL` and `ASSET_VERSION` filled in. It answers
  from the `book-<id>` caches that `library.js` fills when a reader saves a book from the ⋯ menu,
  and keeps the last library listing.

## Design directives

- **Test the reader against public-domain EPUBs** (e.g. Project Gutenberg), never the owner's books.
- **Fetch only what a reader asked for.** No crawling, no prefetching other stories, one second
  between requests. A Cloudflare challenge is a failure with a message telling the reader what to do
  instead; never retry past it.
- **Writes are atomic.** Use `store.write_text` / `write_json`, which write a temp file and rename
  it, or build in a hidden folder and rename (as `epub.save` does). The worker and the web app read
  the same files concurrently.
- **Private everywhere:** `PRIVATE_HEADERS` on dynamic responses, `IMMUTABLE` (a week, `private`)
  only on content that's fixed for a given id and rev.

## Gotchas

- **Never pass `setTimeout` a very negative delay.** Browsers wrap it to 32 bits, so `1000 - Date.now()`
  is either no wait or up to 25 days, alternating every 25 days. It hung the bookmarklet's first fetch.
- **Bump `ASSET_VERSION`** in `pages.py` when changing any `app/static/books/` file (`python3
  tools/bump-version.py app/static/books` does it). Cloudflare caches `/static`, and the service
  worker keys its shell cache on that version.
- **Bump `FORMAT`** in `epub.py` when changing how chapters come out of an EPUB. At startup
  `refresh_all` rebuilds older books from their stored EPUB. Narration survives if the spoken text
  is unchanged.
- **EPUBs from other tools are often slightly malformed**, most often when the title has accents or
  curly quotes: zip names in UTF-8 without the flag saying so, names in decomposed Unicode or
  percent-encoded in links, HTML entities (`&rsquo;`) or bare `&` in the package XML, a byte-order
  mark. Open EPUBs with `epub.open_epub` (not `zipfile.ZipFile`) and parse their XML with `_xml`,
  which tolerate these. "Not a valid EPUB" errors name the part that failed.
- **Damaged zips are rebuilt.** `epub.repair` (run by `save` and `update`) rebuilds a zip whose
  index is cut off, damaged or missing from its entries, as other readers do; the repaired file is
  what's stored, while the book id still hashes the uploaded bytes. A file that isn't a zip gets
  told apart (a web page from a failed download, a Kindle book, a PDF, an archive).
- **Uploading several books at once** sends them one at a time. A failure (a bad file, a dropped
  connection) doesn't stop the rest; the summary lists what was added, what was already there
  (`/upload` answers `existing`), and each failure with its reason.
- **Book ids are content hashes:** `sha256(owner + "\0" + epub)[:12]`. Uploading the same file
  twice is a no-op, and two users get separate copies.
- **Narration can be played while it's still being written.** It grows in
  `audio/.<n>.mp3.tmp` with `<n>.partial.json` recording the bytes and segment start times. Only
  when `audio/<n>.json` exists is chapter n done. `routes._byte_range` serves the partial file with
  Range support because Safari won't play audio without it. MP3s are constant bitrate (48 kbps
  mono), so byte length maps to time and chapters can simply be concatenated for download. "Separate chapters (ZIP)" instead streams a
  stored (uncompressed) zip of one MP3 per chapter, `NN Title.mp3`, from `download-chapters.zip`.
- **Switching narrator throws the audio away.** A book is never read by two voices: `/narrate`
  with a new `voice` writes the `voice` file, then deletes every file in `audio/` (leaving the
  folder, which the worker may be writing into). The worker checks the voice with every sentence
  run, drops its partial and stops when it changes, and won't resume a `.partial.json` recorded in
  another voice. Audio URLs carry `&voice=` beside `?v=<rev>`, since they're cached for a week.
- **Updates keep narration selectively.** `epub.update` keeps the audio of every section whose text
  didn't change and drops the rest. The worker notices a new `rev` and abandons narration started on
  old text.
- **Progress saved offline is replayed later** with the time it was saved (`at`). The server keeps
  whichever save is newer across devices.
- **iOS needs special handling:**
  - Audio can only start from a tap. The reader plays a blip of silence inside the tap to unlock
    the `<audio>` element.
  - With the screen off, iOS suspends the page moments after audio stops. So when a chapter ends
    the reader loops that silence (`keepAlive`) until the next chapter's audio is loaded, or
    narrated, and starts the audio before laying out the next chapter's page (which waits on
    images and fonts and may never finish in the background).
  - The home-screen app's status bar color changes only when the meta tag is replaced, not edited.
  - Layout uses `env(safe-area-inset-*)` throughout `reader.css`.
- **The page text is selectable** (to copy it; a long press on phones) while the rest of the stage
  isn't. A tap or swipe that starts with text selected, or ends with a selection made, only changes
  the selection and never turns the page, and `#viewport` is held at scroll 0 so dragging a
  selection to the edge can't slide the next page in.
- **Following a search result remembers where the reader was** (`returnTo` in `reader.js`): a
  "Back to …" pill over the footer returns to that page. Going on to other results keeps the first
  place; the pill's × forgets it.
- **Pagination uses CSS columns.** Each page is one column exactly as wide as the text area, and
  turning a page slides the strip. A relayout (an image loading, a settings change) returns to an
  anchored element rather than a page number, because the text moves.
- **Royal Road quirks:** `isUnlocked` reads false for every chapter when logged out; only
  subscription-tier chapters are really locked. Royal Road also hides decoy paragraphs with
  per-page classes set to `display: none`, and the importer strips them.
- **Site lists are in several places.** `SERVER_BLOCKED` in `importer.py` decides whether "Check for
  new chapters" runs on the server or through the bookmarklet. `BOOKMARKLET_SITES` and the `SITES`
  regex in `receive.js` must agree with it when adding a site.
- **The worker runs at `nice 10`.** It must stay importable without FastAPI or bs4, since its
  container has neither.
- **Narration stops on battery.** A host job pauses the `tts` container while the Mac is unplugged
  (see `docs/site.md`), so audio stops growing until it's back on the charger. The worker is frozen,
  not stopped, and carries on mid-chapter.
