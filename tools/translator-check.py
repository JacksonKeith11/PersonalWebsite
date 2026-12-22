"""Checks the book translator (app/translator) end to end, with a scripted model in place of Claude.

    python3 tools/translator-check.py

A small invented Chinese EPUB goes into a scratch library; a translation is started through the
page's API, and the worker takes it through every stage and publishes the English book into the
library. Then: the page's gates, pausing, a glossary edit that puts right the paragraphs it touches (and
updates the same library book), a damaged source file, text wrongly left out, the meaning check, a stop
chapter, a usage limit, an outage, a chapter that can't be translated, and deleting. No network and no real model; the scratch folders are removed afterwards.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
scratch = Path(tempfile.mkdtemp(prefix="translator-check-"))
os.environ.update(BOOKS_DIR=str(scratch / "books"), TRANSLATOR_DIR=str(scratch / "translator"),
                  SERIALS_PASSWORD="check-password")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app.books import epub as books_epub  # noqa: E402
from app.books import routes as books_routes  # noqa: E402
from app.books import store as books  # noqa: E402
from app.translator import projects, worker  # noqa: E402
from app.translator import routes as translator_routes  # noqa: E402
from app.translator.lotmtl import prompts, taste  # noqa: E402
from app.translator.lotmtl.llm import FakeBackend, UnreachableError, UsageLimitError  # noqa: E402

failures = 0


def check(ok, what):
    global failures
    print(("ok    " if ok else "FAIL  ") + what)
    if not ok:
        failures += 1


# ------------------------------------------------------------------ the book (invented text)

DOCS = [
    ("part1.xhtml", "<h1>--=[ 第一部 灯匠 ]=--</h1>"),
    ("c1.xhtml", "<h2>第1章　雨夜</h2><p>雨下了一整夜。</p><p>艾伦.格雷站在窗前，望着灰港的街灯。</p>"
                 "<p>“守灯会的人来了。”他低声说。</p>"),
    ("c2.xhtml", "<h2>第2章　来客</h2><p>敲门声响起。</p><p>格雷打开门，门外站着一位守灯会的老人。</p>"),
    ("c3.xhtml", "<h2>第3章　夜行</h2><p>艾伦跟着老人走进灰港的雾里。</p>"),
    ("c4.xhtml", "<h2>第4章　灯塔</h2><p>守灯会的灯塔在海边。</p><p>艾伦.格雷抬头望去。</p>"),
    ("c5.xhtml", "<h2>第5章　终章</h2><p>故事结束了。</p><p>…………</p><p>?醒了，真的吗？为什么？是谁？</p>"
                 "<p>感谢大家的支持。</p>"),
]


def make_epub() -> bytes:
    path = scratch / "source.epub"
    manifest = "".join(f'<item id="d{i}" href="Text/{n}" media-type="application/xhtml+xml"/>'
                       for i, (n, _) in enumerate(DOCS))
    spine = "".join(f'<itemref idref="d{i}"/>' for i in range(len(DOCS)))
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>测试书</dc:title>'
           '<dc:language>zh</dc:language></metadata>'
           f'<manifest>{manifest}</manifest><spine>{spine}</spine></package>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", opf)
        for name, body in DOCS:
            z.writestr(f"OEBPS/Text/{name}", '<?xml version="1.0" encoding="utf-8"?>'
                       '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>测试书</title></head>'
                       f'<body>{body}</body></html>')
    return path.read_bytes()


# ------------------------------------------------------------------ a scripted model

WORDS = {"艾伦": "Allen", "格雷": "Gray", "灰港": "Ashport", "守灯会": "Lamplighters"}
calls = {"n": 0, "about": 0, "down": None, "translate": 0, "repair": 0, "review": 0, "polish": 0, "contextual": set(), "limit_at": None, "broken": set(), "stray": set(),
         "taste": [], "style": []}


# The test book isn't Lord of the Mysteries, so every prompt has to come in the form for other books.
ABOUT = "A mystery in a harbour town."
PROMPTS = {prompts.for_book(getattr(prompts, k), "测试书", ABOUT): getattr(prompts, k)
           for k in dir(prompts) if k.endswith("_SYSTEM")}


def handler(req):
    system = PROMPTS[req.system]
    calls["n"] += 1
    calls["translate"] += system == prompts.TRANSLATE_SYSTEM
    calls["repair"] += system == prompts.REPAIR_SYSTEM
    if calls["down"]:
        raise calls["down"]
    if system == prompts.ABOUT_SYSTEM:
        calls["about"] += 1
        return json.dumps({"about": ABOUT})
    if calls["limit_at"] is not None and calls["n"] >= calls["limit_at"]:
        calls["limit_at"] = None
        raise UsageLimitError("usage limit reached", 1.0)
    if (only := re.search(r"Translate only paragraphs \[(\d+)\] to \[(\d+)\]", req.user)):
        calls["taste"].append(req.model)
        names = ", ".join(re.findall(r"^\S+ = ([^—\n]+?)(?:  —.*)?$", req.user, re.M))   # so no repair is needed
        voice = next((k for k, how in taste.STYLES.items() if how in req.user), req.model)
        return "\n".join(f"[{n}] Paragraph {n} by {voice}, with {names}" for n in range(int(only[1]), int(only[2]) + 1))
    if system == prompts.TRANSLATE_SYSTEM and "THE READER'S TASTE" in req.user:
        calls["style"].append(req.user)
    if system == prompts.CONTEXTUAL_SYSTEM:
        return json.dumps({"contextual": sorted(calls["contextual"])})
    if system == prompts.POLISH_SYSTEM:
        calls["polish"] += 1
        return "none"
    if system == prompts.REVIEW_SYSTEM:
        calls["review"] += 1
        return json.dumps({"mistakes": []})
    if system == prompts.EXTRACT_SYSTEM:
        found = [zh for zh in ("艾伦.格雷", "灰港", "守灯会", "艾伦", "格雷") if zh in req.user]
        return json.dumps({"terms": [{"zh": zh, "category": "person", "gloss": "g"} for zh in found]})
    if system == prompts.DECIDE_SYSTEM:
        zhs = re.findall(r"^- (\S+)  \(occurs", req.user, re.M)
        out = []
        for zh in zhs:
            en = " ".join(WORDS[p] for p in re.split(r"[.]", zh) if p in WORDS) or WORDS.get(zh, "")
            out.append({"zh": zh, "is_term": bool(en), "category": "person", "reasoning": "r",
                        "alternatives": [], "en": en, "contextual": False, "note": "a secret",
                        "review": 0})
        return json.dumps({"decisions": out})
    if system == prompts.SUMMARIZE_SYSTEM:
        return "RECAP\nA short recap.\nPEOPLE\n- Allen Gray | learns: the lamp is out"
    glossary = dict(re.findall(r"^(\S+) = ([^—\n]+?)(?:  —.*)?$", req.user, re.M))
    if system == prompts.REPAIR_SYSTEM:
        body = req.user.split("SOURCE PARAGRAPHS TO TRANSLATE AGAIN:\n", 1)[1].split("\n\n", 1)[0]
    else:
        body = req.user.split("CHAPTER (numbered paragraphs, [0] is the title):\n", 1)[1]
    lines = []
    for line in body.splitlines():
        m = re.match(r"\[(\d+)\] (.*)", line)
        if not m:
            continue
        n, text = m.groups()
        if text.startswith("感谢大家"):
            lines.append(f"[{n}] <omit>")
            continue
        if any(b in text for b in calls["broken"]):
            return "[0] nothing useful"
        names = [glossary.get(zh, en) for zh, en in WORDS.items() if zh in text]
        lines.append(f"[{n}] English paragraph {n}" + (f" with {', '.join(names)}" if names else ""))
    stray = {t for t in calls["stray"] if t in body}
    if stray and system == prompts.TRANSLATE_SYSTEM:
        calls["stray"] -= stray   # once: a paragraph number past the end, as if one were split
        lines.append(f"[{len(lines)}] A stray extra line")
    return "\n".join(lines)


backend = FakeBackend(handler)


def redo(run, seq):
    """Mark a translated chapter as made by an older translator, so all of it is done again."""
    with run.store.tx() as c:
        c.execute("UPDATE outputs SET key='old', made='' WHERE stage='translate' AND seq=?", (seq,))


def drain(w, limit=50):
    """Steps until the worker has nothing left to do."""
    for _ in range(limit):
        if not w.once():
            return True
    return False


try:
    # A library with the source book in it
    source_id = books_epub.save(make_epub(), "reader")
    check(books.load_book(source_id)["title"] == "测试书", "the source book is in the library")

    app = FastAPI()
    app.include_router(translator_routes.router)
    app.include_router(books_routes.router)
    client = TestClient(app, base_url="https://testserver")

    # The gates: a username, then the password
    r = client.get("/books/translate")
    check(r.status_code == 401 and "Username" in r.text, "no username: the library's login")
    client.cookies.set("books_user", "reader")
    r = client.get("/books/translate")
    check(r.status_code == 401 and "password" in r.text.lower(), "no password: the password page")
    check(client.get("/books/translate/api/state").status_code == 401, "the API refuses without the password")
    check("/books/translate" not in client.get("/books").text, "the library hides the link without the password")
    client.cookies.set(auth.COOKIE, auth.token())
    r = client.get("/books/translate")
    check(r.status_code == 200 and r.headers["cache-control"] == "no-store" and "noindex" in r.text,
          "with both: the page, private and uncached")
    check("/books/translate" in client.get("/books").text, "the library links to it")

    state = client.get("/books/translate/api/state").json()
    check([b["id"] for b in state["books"]] == [source_id] and not state["worker"],
          "lists the reader's books, and says the worker is down")

    # Start
    r = client.post("/books/translate/api/projects", json={"book_id": source_id, "model": "gpt"})
    check(r.status_code == 400 and not projects.all_projects(), "an unknown model starts nothing")
    r = client.post("/books/translate/api/projects", json={
        "book_id": source_id, "model": "claude-opus-5-6", "target": 3, "polish": False, "review": False}).json()
    check((r["model"], r["target"], r["polish"], r["review"]) == ("claude-opus-5-6", 3, False, False),
          "a translation starts with the settings chosen, the polish and meaning check among them")
    shutil.rmtree(projects.ROOT / r["id"])
    r = client.post("/books/translate/api/projects", json={"book_id": source_id})
    check(r.status_code == 201, "starts a translation")
    pid = r.json()["id"]
    check(client.post("/books/translate/api/projects", json={"book_id": source_id}).status_code == 409,
          "won't start a second one of the same book")
    other = TestClient(app, base_url="https://testserver",
                       cookies={"books_user": "someone", auth.COOKIE: auth.token()})
    check(other.post("/books/translate/api/projects", json={"book_id": source_id}).status_code == 404,
          "someone else can't translate the reader's book")
    check(other.post(f"/books/translate/api/projects/{pid}", json={"paused": True}).status_code == 404,
          "or touch the reader's translation")

    # The worker takes it all the way
    w = worker.Worker(backend)
    projects.CHUNK, worker.LOOKAHEAD = 2, 2
    calls["stray"] = {"敲门声响起"}   # chapter 2's first answer comes back misnumbered
    w.once()
    run = w.runs[pid]
    seq = {c.title: c.seq for c in run.store.chapters()}
    check(set(run.store.outputs("translate")) == {seq["来客"], seq["雨夜"]} and
          set(run.store.outputs("extract")) == {seq[t] for t in ("雨夜", "来客", "夜行", "灯塔")},
          "the first chunk is translated after finding names two chapters further on")
    check(drain(w), "the worker runs out of work")
    projects.CHUNK, worker.LOOKAHEAD = 10, 30
    check(run.store.output_data("translate", seq["来客"])["retried"] and not calls["stray"],
          "a misnumbered answer gets one full retry instead of failing the chapter")
    status = projects.status(pid)
    check(status.get("state") == "done" and status.get("translated") == 5 and status.get("chapters") == 5,
          f"all five chapters translated (state {status.get('state')}, {status.get('translated')})")
    check(calls["about"] == 1, "a book that isn't Lord of the Mysteries is described to the model, once")
    english_id = status.get("book_id")
    book = english_id and books.load_book(english_id)
    check(bool(book) and book["owner"] == "reader", "the English book is in the reader's library")
    check(book and book["title"] == "测试书 (English)", f"titled after the source ({book and book['title']})")
    text = " ".join(" ".join(json.loads((books.BOOKS_DIR / english_id / "chapters" / f"{i}.json").read_text()))
                    for i in range(len(book["chapters"])))
    check("Allen Gray" in text and "Ashport" in text and not re.search(r"[\u4e00-\u9fff]{3}", text.split("Glossary")[0]),
          "its chapters are English, with the glossary's names")
    check("a secret" not in text, "the book's glossary leaves out the translator's notes")
    last = run.store.output_data("translate", seq["终章"])
    check(run.store.chapter(seq["终章"]).paras[2].startswith("□醒了") and last["paras"][2] == "* * *",
          "a character the source lost is marked, and a row of dots is a scene break")
    check(any("left out as an author's note: 感谢大家" in x for x in last["warnings"]),
          "a paragraph left out is reported")
    glossary = projects.glossary(pid)
    check({"艾伦.格雷", "灰港", "守灯会"} <= {t["zh"] for t in glossary}, "the page's glossary is written")
    state = client.get("/books/translate/api/state").json()
    check(state["worker"] is False or state["worker"] is True, "state reports the worker")
    view = state["projects"][0]
    check(view["english"]["id"] == english_id and state["books"] == [],
          "the page links the English book, and offers neither book for a new translation")
    warned = client.get(f"/books/translate/api/projects/{pid}/warnings").json()
    check(warned and all(c["warnings"] and c["label"].startswith("Chapter") for c in warned)
          and view["status"]["warned"] == len(warned)
          and view["status"]["warnings"] == sum(len(c["warnings"]) for c in warned),
          f"the page gets each chapter's warnings ({len(warned)} chapter(s))")
    updated = projects.status(pid)["updated"]
    before = calls["n"]
    check(not w.once() and projects.status(pid)["updated"] == updated and calls["n"] == before,
          "a finished translation isn't rescanned until something changes")

    # Accepting another form of a rendering redoes the warnings, without the model
    count = lambda found: sum(len(c["warnings"]) for c in found)  # noqa: E731
    flagged = [c for c in warned if any("艾伦.格雷" in x for x in c["warnings"])]
    r = client.post(f"/books/translate/api/projects/{pid}/glossary",
                    json={"zh": "艾伦.格雷", "en": "Allen Gray", "accept": ["Allen, Gray"]})
    check(r.status_code == 200 and flagged, "accepting another form of a flagged name is queued")
    drain(w)
    after = client.get(f"/books/translate/api/projects/{pid}/warnings").json()
    check(not any("艾伦.格雷" in x for c in after for x in c["warnings"]) and count(after) < count(warned)
          and calls["n"] == before, f"its warnings go, with no requests ({count(warned)} -> {count(after)})")
    check(next(t for t in projects.glossary(pid) if t["zh"] == "艾伦.格雷")["accept"] == ["Allen, Gray"],
          "the page's glossary shows the accepted form")
    check(client.post(f"/books/translate/api/projects/{pid}/glossary",
                      json={"zh": "灰港", "en": "Ashport", "accept": ["x" * 61]}).status_code == 400,
          "an overlong accepted form is refused")

    # A glossary edit puts right the paragraphs using the term, and updates the same book
    rev = book["rev"]
    r = client.post(f"/books/translate/api/projects/{pid}/glossary", json={"zh": "灰港", "en": "Greyhaven"})
    check(r.status_code == 200 and r.json()["pending_edits"] == 1, "a glossary change is queued")
    check(client.post(f"/books/translate/api/projects/{pid}/glossary", json={"zh": "", "en": "x"}).status_code == 400,
          "an empty term is refused")
    before, repairs = calls["translate"], calls["repair"]
    check(drain(w), "the worker puts right the affected chapters")
    book = books.load_book(english_id)
    text = " ".join(" ".join(json.loads((books.BOOKS_DIR / english_id / "chapters" / f"{i}.json").read_text()))
                    for i in range(len(book["chapters"])))
    check("Greyhaven" in text and "Ashport" not in text.split("Glossary")[0], "the new rendering is used")
    check(book["rev"] > rev and projects.status(pid)["book_id"] == english_id, "in the same library book, updated")
    check(calls["translate"] == before and calls["repair"] - repairs == 2,
          f"with one request for each of the two chapters naming it ({calls['repair'] - repairs}), and none done again whole")
    check(not projects.pending_edits(pid), "the edit queue is emptied")

    # A project from before this version of the translator is brought up to date once
    run.store.set_meta("mended", "")
    old = run.store.chapter(seq["终章"])
    old.paras[2] = old.paras[2].replace("□", "?")
    old.paras.insert(1, "请记住本书首发域名：。手机版阅读网址：")
    data = run.store.output_data("translate", old.seq)
    data["paras"].insert(2, "Remember this website!")
    first = run.store.chapter(seq["雨夜"])
    story = [f"第{n}盏灯亮了。" for n in range(1, 20)]
    first.stripped = ["PS：求月票~"] + story   # what an older version took for the author's note
    run.store.set_meta("notes", "")
    run.store.update_output_data("translate", old.seq, data)
    run.store.set_meta("cleaned", "")
    run.store.replace_chapters([{old.seq: old, first.seq: first}.get(c.seq, c)
                                for c in run.store.chapters(kinds=("chapter", "extra", "note"))])
    with run.store.tx() as c:
        c.execute("UPDATE terms SET version='' WHERE zh='守灯会'")
        c.execute("UPDATE outputs SET key='old', made='' WHERE stage='translate'")   # as a new prompt does
    begun = projects.read_json(projects.ROOT / pid / "project.json")
    del begun["polish"]
    projects.save({**begun, "review": False})
    calls["contextual"], run.quiet, before = {"守灯会"}, None, calls["translate"]
    reviews, polishes = calls["review"], calls["polish"]
    client.post(f"/books/translate/api/projects/{pid}", json={"retry": True})
    check(run.store.term("守灯会").status == "decided" and drain(w)
          and calls["translate"] - before == 5, "an older project is taken up again, every chapter")
    check(calls["review"] - reviews == calls["polish"] - polishes == 5,
          "each chapter translated is polished and checked for meaning once")
    check(run.store.chapter(first.seq).paras[-19:] == story and
          len(run.store.output_data("translate", first.seq)["paras"]) == len(run.store.chapter(first.seq).paras) + 1,
          "story it had left out as an author's note is put back and translated")
    check(run.store.chapter(seq["终章"]).paras[2].startswith("□"), "its source text is mended")
    check(len(run.store.chapter(seq["终章"]).paras) == 4 and "Remember this website!" not in
          run.store.output_data("translate", seq["终章"])["paras"], "and the adverts in it are taken out")
    entry = next(t for t in projects.glossary(pid) if t["zh"] == "守灯会")
    check(entry["contextual"], "its terms that are also ordinary words are marked")

    # The page can set or clear that mark. The English has the title already, so nothing is asked
    saved = client.get("/books/translate/api/state").json()["projects"][0]
    check(saved["polish"] and saved["review"], "it gets the polish and the meaning check, as a new one does")
    before = calls["n"]
    client.post(f"/books/translate/api/projects/{pid}/glossary",
                json={"zh": "守灯会", "en": "Lamplighters", "contextual": False})
    drain(w)
    entry = next(t for t in projects.glossary(pid) if t["zh"] == "守灯会")
    check(not entry["contextual"] and calls["n"] == before and not projects.status(pid)["stale"],
          "the page clears the mark, and chapters that already follow the glossary are left alone")
    r = client.post(f"/books/translate/api/projects/{pid}", json={"polish": False, "review": False}).json()
    cfg = run.cfg(projects.load(pid))
    check(not (r["polish"] or r["review"] or cfg.polish or cfg.review), "the page can switch both off, and they stay off")

    # The taste test: blind pairs, made while the translation is paused, from chapters already read
    api = f"/books/translate/api/projects/{pid}/taste"
    r = client.get(f"/books/translate/taste/{pid}")
    check(r.status_code == 200 and pid in r.text and r.headers["cache-control"] == "no-store" and "noindex" in r.text
          and TestClient(app, base_url="https://testserver").get(f"/books/translate/taste/{pid}").status_code == 401
          and other.get(api).status_code == 404 and other.post(api, json={"more": True}).status_code == 404,
          "the taste test's page and API are behind the same gates")
    taste.PARAS, taste.CHARS, projects.TASTE_ROUND = (1, 3), (5, 100), 2
    fourth = next(i for i, c in enumerate(books.load_book(english_id)["chapters"]) if c["title"].startswith("Chapter 4"))
    books.write_json(books.BOOKS_DIR / english_id / "progress.json", {"chapter": fourth})
    client.post(f"/books/translate/api/projects/{pid}", json={"paused": True})
    client.post(api, json={"more": True})
    check(client.get(api).json()["making"] and client.post(api, json={"more": True}).status_code == 409 and run.should_stop(),
          "asking for passages interrupts the translation, and asking twice doesn't count twice")
    calls["limit_at"], before = calls["n"] + 1, calls["translate"]
    try:
        w.once()
        check(False, "a usage limit stops the passages")
    except worker.Limit:
        check(not client.get(api).json()["pairs"], "a usage limit stops the passages")
    check(drain(w) and projects.status(pid)["state"] == "paused", "they are made while it's paused, and it stays paused")
    view = client.get(api)
    d = view.json()
    pairs = projects.taste(pid)["pairs"]
    check(all({p["a_is"], p["b_is"]} == set(taste.STYLES) for p in pairs) and len(d["pairs"]) == 2 and not d["making"]
          and set(calls["taste"]) == {"claude-opus-5-5"}, "each pair compares the two styles, in the book's own model")
    # A judged pair from when it also compared models: an example for the translator, not on the page
    projects.write_json(projects.ROOT / pid / "taste.json", {**projects.taste(pid), "pairs": pairs + [
        {**pairs[0], "id": "0-1", "a": ["Old pick"], "a_is": "claude-opus-5-5", "b_is": "claude-opus-5-6"}]})
    projects.write_json(projects.ROOT / pid / "picks.json", {"picks": {"0-1": {"pick": "a", "why": "older"}}, "retired": []})
    check(len(client.get(api).json()["pairs"]) == 2, "a pair that compared models isn't shown")
    check({run.store.chapter(p["seq"]).gnum for p in pairs} <= {1, 2, 3}, "from chapters before the reader's place")
    check("_is" not in view.text and "results" in d and d["results"] is None,
          "the page isn't told which version is which")
    check(client.post(api, json={"id": "9-9", "pick": "a"}).status_code == 400 and
          client.post(api, json={"id": pairs[0]["id"], "pick": "c"}).status_code == 400, "a pick must be a real one")
    client.post(api, json={"id": pairs[0]["id"], "pick": "b"})
    d = client.post(api, json={"undo": pairs[0]["id"]}).json()
    check(not any(p["pick"] for p in d["pairs"]), "a pick can be undone")
    client.post(api, json={"id": pairs[0]["id"], "pick": "a", "why": "  less\n stiff " + "x" * 300})
    d = client.post(api, json={"id": pairs[1]["id"], "pick": "same"}).json()
    check(d["results"]["winner"] is None and sum(d["results"]["counts"].values()) == 1 and d["results"]["same"] == 1
          and d["results"]["using"] == d["pairs"][0]["a_is" if pairs[0]["a_is"] == "freer" else "b_is"] == "More natural English",
          "then the page shows what was picked")
    check(client.post(api, json={"undo": pairs[0]["id"]}).status_code == 409, "and the picks are final")
    client.post(f"/books/translate/api/projects/{pid}", json={"paused": False})
    before, calls["style"] = calls["translate"], []
    redo(run, seq["终章"])
    drain(w)
    check(calls["translate"] - before == 1 and len(calls["style"]) == 1 and "Because: less stiff" in calls["style"][0]
          and "Old pick" in calls["style"][0] and taste.LEAN["freer"] in calls["style"][0] and "opus" not in calls["style"][0].lower(), "the next chapter translated follows the picks; no other is redone")
    d = client.post(api, json={"forget": True}).json()
    check(not d["pairs"] and not taste.guidance(*projects.judged(pid), 99), "forgetting the picks starts afresh")

    # Pause, and a stop chapter
    client.post(f"/books/translate/api/projects/{pid}", json={"paused": True})
    client.post(f"/books/translate/api/projects/{pid}/glossary", json={"zh": "守灯会", "en": "Lamp Guild"})
    before = calls["n"]
    check(not w.once() and calls["n"] == before, "paused: no requests")
    check(projects.status(pid)["state"] == "paused" and not projects.pending_edits(pid),
          "paused, with glossary edits still taken in")
    r = client.post(f"/books/translate/api/projects/{pid}", json={"paused": False, "target": 2, "model": "claude-haiku-5-5"})
    check(r.status_code == 200 and r.json()["target"] == 2, "resumes with a stop chapter and a lighter model")
    r = client.post(f"/books/translate/api/projects/{pid}", json={"model": "claude-opus-5-6"})
    check(r.status_code == 200 and w.run_for(pid).cfg(projects.load(pid)).models["translate"] == "claude-opus-5-6", "Opus 5.6 can be picked, and the worker uses it")
    client.post(f"/books/translate/api/projects/{pid}", json={"model": "claude-haiku-5-5"})
    check(client.post(f"/books/translate/api/projects/{pid}", json={"model": "gpt"}).status_code == 400,
          "an unknown model is refused")
    drain(w)
    status = projects.status(pid)
    check(status["chapters"] == 2 and status["state"] == "done",
          f"only chapters up to the stop chapter count ({status['chapters']})")

    # A usage limit: the worker reports it, then waits
    client.post(f"/books/translate/api/projects/{pid}", json={"target": None})
    client.post(f"/books/translate/api/projects/{pid}/glossary", json={"zh": "艾伦", "en": "Alan"})
    calls["limit_at"] = calls["n"] + 2
    try:
        drain(w)
        check(False, "a usage limit stops the step")
    except worker.Limit as e:
        check(e.until == 61.0 and not e.error, "a usage limit stops the step, with the reset time")
    check(drain(w), "and the next pass carries on")

    # No connection: the chapter waits, however often it's tried, and the page says why
    redo(run, seq["来客"])
    run.quiet = None
    calls["down"] = UnreachableError("ECONNREFUSED")
    lost = 0
    for _ in range(worker.MAX_FAULTS + 2):
        try:
            w.once()
        except worker.Limit as e:
            lost += bool(e.error) and e.until > time.time() + 60
    check(lost == worker.MAX_FAULTS + 2 and not run.status["attempts"], "an outage is never held against a chapter")
    idle, worker.IDLE = worker.IDLE, 0.01
    w.wait(time.time() + 0.05, "waiting", "ECONNREFUSED")
    worker.IDLE = idle
    view = client.get("/books/translate/api/state").json()["projects"][0]["status"]
    check(view["state"] == "waiting" and view["error"] == "ECONNREFUSED", "the page can say it can't reach Claude")
    calls["down"] = None
    check(drain(w) and projects.status(pid)["state"] == "done" and not projects.status(pid)["failed"],
          "and it carries on by itself")
    # A fault at Claude's end that keeps meeting the same chapter is in the end that chapter's
    redo(run, seq["来客"])
    run.quiet, calls["down"] = None, UnreachableError("500", answered=True)
    for _ in range(worker.MAX_FAULTS):
        try:
            w.once()
        except worker.Limit:
            pass
    drain(w)
    check([f["label"] for f in projects.status(pid)["failed"]] == ["Chapter 2"], "a chapter Claude always fails on is skipped in the end")
    calls["down"] = None
    client.post(f"/books/translate/api/projects/{pid}", json={"retry": True})
    drain(w)

    # A stop chapter takes in the prologue and interludes before it
    kept = run.store.chapters(kinds=("chapter", "extra", "note"))
    changed = run.store.chapters(kinds=("chapter", "extra", "note"))
    changed[1].kind, changed[1].gnum = "extra", None
    run.store.replace_chapters(changed)
    check([c.seq for c in run.targets({"target": 3})] == [c.seq for c in kept[:3]], "a stop chapter takes in an interlude before it")
    run.store.replace_chapters(kept)

    # A chapter that can't be translated is skipped after two tries, until Try again
    calls["broken"] = {"故事结束了"}
    redo(run, seq["终章"])
    run.quiet = None
    with books.BOOKS_DIR.joinpath(english_id, "book.json").open() as f:
        rev = json.load(f)["rev"]
    drain(w)
    status = projects.status(pid)
    check([f["label"] for f in status["failed"]] == ["Chapter 5"] and status["state"] == "done",
          f"a broken chapter is skipped after two tries ({status['failed']})")
    check("paragraph problem" in status["failed"][0]["error"], "and the page is told why")
    calls["broken"] = set()
    client.post(f"/books/translate/api/projects/{pid}", json={"retry": True})
    drain(w)
    check(not projects.status(pid)["failed"], "Try again clears it, and it's done")

    # Deleting keeps the English book
    check(client.delete(f"/books/translate/api/projects/{pid}").status_code == 200, "deletes")
    w.once()
    check(not (projects.ROOT / pid).exists() and books.load_book(english_id),
          "the worker removes the project; the English book stays")
    check(client.get("/books/translate/api/state").json()["projects"] == [], "the page no longer lists it")

    # Without a password set on the server the page is off for everyone
    auth.PASSWORD = ""
    check(client.get("/books/translate").status_code == 403 and
          client.get("/books/translate/api/state").status_code == 401, "no SERIALS_PASSWORD: switched off")
finally:
    shutil.rmtree(scratch, ignore_errors=True)

print("all translator checks passed" if not failures else f"{failures} translator check(s) failed")
sys.exit(1 if failures else 0)
