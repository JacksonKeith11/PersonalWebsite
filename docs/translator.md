# Translator: Chinese web novels into English, from the library

Read this before changing `app/translator/`, `app/static/books/translate.*`, `app/static/books/taste.js`, `Dockerfile.translator`,
`tools/translator-check.py` or `tools/sync-translator.sh`.

## What it does

`/books/translate` starts, pauses and steers translations of books in the library, from a phone.
The English book is an ordinary library book owned by the same reader, and it grows as chapters
are done.

- **The translator itself** is `lotmtl`, a package whose home is the separate repo
  `JacksonKeith11/Webnovel-translator` (its README explains the pipeline: glossary extraction and
  decisions, recaps, numbered paragraph-by-paragraph translation, checks and repairs, content keys
  so only stale chapters are redone). It is copied into `app/translator/lotmtl/` by
  `tools/sync-translator.sh <checkout>`, which records the upstream commit in `lotmtl/UPSTREAM`.
  Change it in that repo, then sync; don't edit the copy here.
- **`worker.py`** runs in the `translator` container (`python -m app.translator.worker`). It serves
  projects oldest first, a chunk of ten new chapters at a time (`projects.CHUNK`): extract terms
  from every chapter up to the chunk and thirty past it (`LOOKAHEAD`), decide new terms, summarize, translate the chunk plus bring up to date up to ten
  earlier chapters a glossary change left behind, then rebuild the English EPUB from every translated
  chapter and `epub.save` it (first time) or `epub.update` it (after), which keeps the book's id,
  reading position and the narration of unchanged chapters.
- **On the plan:** requests go through Claude Code (`claude -p`, the `claude-code` backend) signed in
  with `CLAUDE_CODE_OAUTH_TOKEN`, so they count against the owner's Claude plan, not an API bill.
  On a usage limit the worker sleeps until the reset (plus a minute; 30 minutes if the message
  doesn't say) and carries on. All projects wait together, since the limit is the account's. When
  Claude can't be reached it waits the same way, five minutes at a time.
- **The page** (`routes.py`, `page.py`, `translate.js`) polls `/books/translate/api/state` every 5 s
  while visible. Per project: progress, what the worker is doing, Pause/Resume, Read (the English
  book), Try again (shown after failures, errors and during a limit wait, where it ends the wait),
  settings (translate model, stop after chapter N, check each chapter's meaning, delete), the
  glossary (search, change a rendering, mark "not a term" or "also an ordinary word", add a term,
  and "Worth a look": terms sharing one English word), each translated chapter's warnings (from
  `warnings.json`, loaded when opened), skipped chapters with the reason, and the worker's recent log.
- **The taste test** (`/books/translate/taste/<id>`, `taste.js`, linked from each project) shows ten
  passages in two unlabelled versions, and the reader picks. The versions are two directions given to
  the book's own model, closer to the Chinese or more natural English (`lotmtl/taste.py`). The picks and reasons go into the translate and polish
  prompts of later chapters (`taste.guidance`: the style, and three examples). The owner chose more natural English, so that is
  the style (`projects.STYLE`) until a book's picks clearly favor the other. It once compared Opus 5.5
  with 5.6 too, until the owner had that taken out; those pairs are hidden, but ones already judged still serve as examples.
- **Files:** `projects.py`'s docstring is the map of `data/translator/<id>/`. The web side writes only
  `project.json`, `picks.json` and `edits/`; the worker writes `status.json`, `glossary.json`,
  `warnings.json`, `taste.json` and the SQLite store,
  and `data/translator/worker.json` (a heartbeat every 30 s; the page says the service is down after
  two minutes without one).

## Design directives

- **Only the worker opens a project's SQLite store.** The two containers share `data/` through a
  bind mount; SQLite locking across them isn't something to rely on. Everything the page changes
  goes through `project.json` or an edit file, and everything it shows comes from JSON the worker
  writes.
- **Gated twice.** Every chapter spends the owner's plan, so the page and API need the books
  username *and* the serials password, and with `SERIALS_PASSWORD` unset the page is off for
  everyone (unlike `auth.authorized`, which lets everyone in when it's unset). The library's
  "Translate" link shows only to readers past both.
- **Changes land between chapters.** Pause is checked before each chapter starts (`should_stop` in
  `run_direct`), so the chapter in flight finishes (a minute or several). Glossary edits are applied
  before each chunk and during waits, never mid-stage, since a prepared request already has the old
  glossary in it.
- **The library copy is rebuilt whole** each chunk. It costs a few seconds at full length (1,400
  chapters: export 0.3 s, `epub.update` 3 s, the pending scan under a second), which is nothing
  next to a chapter's model call.
- **Tuned for Lord of the Mysteries, and fit for others.** The prompts are written for it, and a book
  whose title contains 诡秘之主 gets them as they are, the seed glossary and the English title "Lord of
  the Mysteries". For any other book one request describes it from its opening (`stages.describe`, kept
  in the store as `about`), and `prompts.for_book` puts that in place of the brief and swaps the lines
  that only hold for LotM (`_ELSEWHERE`). When you edit a prompt line listed there, edit its pair too: a test fails if
  one no longer matches. Such a book is titled "<source title> (English)" and starts with an empty glossary.
- **Finding the chapters** (`epub_in.classify`): the numbering that fits the most headings (章, 回, 节, 话,
  集/幕, "Chapter N", or bare numbers) is used for the whole book, from ordinary paragraphs if the
  file has no headings, and a file may hold several chapters. 卷 and 部 are both volumes, alone or in
  the chapter's heading. 楔子, 序章, 间章, 尾声 and the like are story and go by their own English name; an unnumbered document between
  chapters is an author's note only if it talks like one. This only runs when a project starts: a
  stored book keeps its chapter list, so changing the rules never renumbers one under way.

- **A new version brings old projects up to date itself.** `Run.upgrade` runs once per version of
  each thing (marks in the store's `meta` table): it puts back story once dropped as an author's note
  (`NOTES_VERSION`), repairs the stored source text (`MEND_VERSION`), takes the website adverts out of it (`CLEAN_VERSION`) and loads the starting glossary again (by the file's hash), skipping any term
  the reader set. So a correction for everyone's *Lord of the Mysteries* goes in
  `lotmtl/seeds/lotm-seed.tsv`. A new `TRANSLATE_VERSION` or a changed term does the rest: the
  chapters become stale and are redone, ten per chunk alongside new ones, in book order.
- **Each chapter is polished, then checked for meaning** (`polish` and `review` in `project.json`, both
  on unless the New translation form or Settings turns them off; `projects._defaults` turns them on for translations begun before
  the polish existed). The polish takes about 25 paragraphs at a time (`TranslateStage.SECTION`):
  given a whole chapter it changed 18 and 15 paragraphs of chapters 13 and 16, in sections 44 and 67.
  The check takes about 35 (`CHECKED`) and answers in a JSON schema. Given whole chapters and asked
  for plain lines, it found 37 of 45 planted mistakes against 17 of 18, and one garbled reply in
  sixteen passed for "no mistakes". Together they add about five to eight requests a chapter. They
  aren't in the translate key: switching one redoes nothing, and applies to chapters translated from
  then on. If a section can't be checked after two tries, its polish is dropped, since nobody has
  compared it with the Chinese, and a warning says so.
- **The taste test stays blind and spoils nothing.** The API leaves out which version is which until
  every pair is judged, and picks are final after that. Passages come from chapters before the
  reader's place in the English book (or the first ten), and a chapter is only shown examples from
  chapters before it. A lead counts only if guessing would rarely give it (5 of 5, 8 of 10). The
  style and the picks aren't in the translate key, so they never redo a chapter.
- **A taste test comes first.** Asking for one stops a translation after the chapter in flight, and
  works while it's paused (`should_stop`, `Run.taste`). One pair a step, its two versions at once.
  A passage gets its whole chapter as context, so a round costs about 300,000 tokens in and 20,000
  out, as much of the plan as three or four chapters. The versions aren't checked for meaning.
- **Recaps carry notes on people** (how they speak, what they call others, what they learned), and
  `lotmtl/cast.py` turns those of the chapters before one into its character sheet. No request of its
  own; it only looks back, so it can't give away what's to come.

## Gotchas

- **The owner's source EPUB is damaged,** which `lotmtl/mend.py` works around. It went through
  GB2312, so 祂 (a god's pronoun) and other characters it lacks became a half-width `?`: about
  2,600, now marked □, which the prompts explain. In 63 paragraphs a byte was lost too, and the
  rest of the line was read half a character out of step; putting it back recovers most of it.
  A clean EPUB would still be better, but it means starting a new translation.
- **The EPUB is also full of adverts.** About 1,000 paragraphs in 400 chapters: "remember this site's
  address", a site's name inside a sentence, `&1t;/p>`, vote requests with the "PS" half eaten.
  `lotmtl/clean.py` removes them by rule. A story line must never go, so when adding a rule, run it
  over the whole book and read everything it takes out: the first draft dropped lines of "……" and
  "%#@&&*". Cleaning shifts paragraph numbers, so `stages.clean_store` drops the same paragraphs from
  the saved translations; a chapter with only whole paragraphs removed isn't translated again, one
  with a paragraph trimmed is.
- **Lines that come back** (`lotmtl/echoes.py`): 87 sentences of 14 characters or more recur in later
  chapters, prayers and quoted letters mostly. The translator gets the earlier English, and the polish
  isn't allowed to reword it. Shorter repeats are stock gestures, better varied.
- **Contextual terms.** 观众 is the Sequence Spectator, but also a cinema's audience. Insisting on a
  rendering there made the repair write "a Spectator in a cinema". A term in category `contextual`
  is shown to the translator as the name or title only, and isn't checked. Mark sparingly: only when
  the ordinary sense needs a different English word. A first version of the prompt asked for any
  ordinary word and got 42 terms, East Borough and Giant among them; asked this way it gets four.
- **Word boundaries** (`glossary.Binding`) are judged from the whole book's character pairs, so 红月
  isn't found in 绯红月光, nor 道格 (Doug) in 知道格斗. It takes 2-3 s to build, once per store.
- **Chapters are prepared as they start,** not all at once, because each prompt carries the end of the
  previous chapter's English, which may have been translated seconds earlier.
- **A "PS" at the start of a chapter is only that line.** Everything after a PS used to go, and chapter
  1295 opens with one, so it lost 57 of its 61 paragraphs. Now, when more follows than a note has
  (`NOTE_MAX`), only the line goes, unless what follows repeats the chapter (781 has a second copy
  of itself after its PS). `stages.restore_story` does the same for books already stored.
- **Lines the model adds** under a paragraph, after a blank line or as a tag (`</chapter>`), used to join
  it and could reach the book. `parse_numbered` leaves them out and the paragraph is asked for again.
- **Omissions are reported.** `<omit>` is for author's notes, but it once hid a dropped footnote and a
  merged paragraph. Each now gets a second opinion in the repair round, then a warning.
- **Paragraph numbers in warnings count the Chinese.** The export joins a lead-in (He said,) to the
  speech after it, so the reader has fewer paragraphs. Glossary notes stay out of the book: they
  give the story away.
- **Why the look-ahead.** The extractor reads one chapter at a time on low effort and misses names
  that only stand out when they come up again. Without it, deciding the terms a later chunk turned
  up made earlier chapters stale: in the first real run, 5 of the first 15 chapters were translated
  twice within minutes. Extracting thirty chapters ahead costs nothing extra (each chapter is still
  extracted once), but the first chunk waits for about forty extractions before its first
  translation.
- **Renderings count in any grammatical form.** The term check (`lotmtl.glossary.rendering_pattern`)
  lets each word of a rendering be inflected (Beyonders, pence, a Nighthawk for Nighthawks, lost
  control), numbers be spelled out (Sequence Seven) and words be hyphenated. Before this, nearly
  every warning on the first 30 chapters was a plural, and each cost a repair request. For a word
  no rule covers, a term's "Also accept" list (`accept` in the store, edited on the page) adds other
  forms. Neither is part of a translation's key, so changing them translates nothing again: the
  worker recomputes the saved warnings instead (`Run.recheck`, run when `CHECK_VERSION` or the
  glossary changes, with no model calls).
- **Warnings are kept chapters.** A chapter is saved when only soft problems remain after one repair
  (a glossary rendering not found, an avoided rendering used); hard ones (missing, duplicate or
  empty paragraphs, Chinese left in) fail it. A reply with a paragraph number past the end gets one
  full retry with a numbering note (`retried` in the output), since a split paragraph shifts every
  later one and can't be fixed paragraph by paragraph; that used to fail the chapter outright.
- **A finished project isn't rescanned** every pass: once a step finds nothing to do, the worker
  remembers `project.json`'s mtime and skips the project until it changes or a glossary edit lands
  (`Run.quiet`, cleared in `apply_edits`). It's in memory, so a restart rescans once.
- **Claude Code in the image** is the native binary from its npm package
  (`@anthropic-ai/claude-code-linux-<arch>`), fetched with Python so the image needs no apt or
  Node. It's pinned by `CLAUDE_CODE_VERSION` in `Dockerfile.translator` and doesn't update itself.
  A new Claude model can need a newer one (Opus 5.6 needs 2.1.354), so bump it when adding a model to
  `projects.MODELS`.
- **The model is part of each chapter's key**, so changing a book's model translates its finished
  chapters again. The other stages stay on lotmtl's default model whatever the page says.
- **The deploy job only names `web tts`.** `web` `depends_on: translator`, which is what makes
  `docker compose up -d --build web tts` build and start it too. Removing that dependency would
  leave the translator on its old image forever.
- **`init: true`** on the service lets a redeploy's SIGTERM stop the worker at once; Python as PID 1
  would ignore it and wait out the 10 s kill timeout. A chapter cut off by a redeploy is redone.
- **An outage isn't a failure.** With no connection `claude -p` retries for three minutes and then
  reports an ordinary error; counted against chapters, a night offline would have skipped the rest
  of the book. `llm.UnreachableError` (no connection, overload, a 5xx) puts the chapter back and the
  worker waits (state "waiting" with the reason in `error`). A fault that Claude itself reports at the same chapter twelve
  times (`MAX_FAULTS`) does skip it, in case that chapter is what sets it off.
- **Failures:** a chapter that fails a stage twice (a reply that can't be read or repaired, a refusal) is
  skipped and listed on the page until Try again. A crash inside a project's step marks that project
  "error" and skips it until its `project.json` changes, so one bad book can't stall the others.
- **A missing or expired token** shows on the page as "Claude Code isn't signed in" (with a note when
  `CLAUDE_CODE_OAUTH_TOKEN` is empty); the worker retries every 15 minutes or at Try again. Tokens
  from `claude setup-token` last about a year.
- **Deleting a translation** removes `data/translator/<id>/` (the worker does it, so it never yanks
  a store out from under itself). The English book stays in the library.
- **Glossary changes touch only the paragraphs that need it.** The translate key includes the glossary
  entries a chapter uses, so a new or changed one makes every chapter using it stale. Each output also
  keeps what its key was made from (`made` in the store). If only the glossary moved, `Stage.settle`
  passes a chapter whose English already follows it, with no request, and `TranslateStage.start`
  sends one repair for just the paragraphs that don't. In the first forty chapters about 35 redos came from late names, and
  the English really lacked the name in about five. A new model or prompt version, or a changed source, still redoes the
  whole chapter. A paragraph put right this way isn't polished or checked for meaning again. Recaps are redone only if a name in them changed or a new person is missing.
- **Chapters from before `made` existed** get it worked out (`Stage.recover`): the glossary without some
  of the entries newer than the chapter has to give its key. If nothing does, it's redone whole.

## Checks

`python3 tools/translator-check.py` (in `check-all.sh`, a few seconds): an invented Chinese EPUB in a
scratch library, a scripted model in place of Claude, the real routes and worker. It covers the
gates, starting, the whole pipeline into the library, a glossary edit putting right only the paragraphs
that use the term in the same library book, a damaged source file, bringing an older project up to
date, story put back, a book that isn't LotM, contextual terms, omissions, the meaning check, pausing, a stop chapter, a usage limit, an outage, a chapter
skipped after two failures and Try again, the taste test, deleting, and the page being off without a password.
The real image: `docker build -f Dockerfile.translator .` then `docker run --rm <image> claude --version`.
