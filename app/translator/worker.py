"""Translation worker (the `translator` service). Run: python -m app.translator.worker

Takes each running project through the translator a chunk of chapters at a time (extract terms,
decide the new ones, summarize, translate, plus any earlier chapter a glossary change made stale),
then rebuilds the English EPUB from every translated chapter and saves it into the owner's library,
so the book there grows as the translation goes. Requests go through Claude Code on the owner's
Claude plan (CLAUDE_CODE_OAUTH_TOKEN), so they count against the plan's usage limits: on a limit
the worker sleeps until it resets and carries on. When Claude can't be reached it tries again every
few minutes. Neither counts against a chapter.

Only this process opens a project's SQLite store; the web side talks to it through files (see
projects.py). Pausing, deleting and glossary edits are picked up between chapters.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.books import epub
from app.books import store as books

from . import projects
from .lotmtl import prompts, taste
from .lotmtl.clean import CLEAN_VERSION
from .lotmtl.cli import SEED, load_tsv
from .lotmtl.config import Config
from .lotmtl.decide import audit, decide
from .lotmtl.epub_in import NOTES_VERSION, classify, read_epub
from .lotmtl.export import EXPORT_VERSION, write_epub
from .lotmtl.glossary import CONTEXTUAL, consistency_problems
from .lotmtl.llm import BackendSetupError, ClaudeCodeBackend, ModelError, RetryLater, UnreachableError
from .lotmtl.mend import MEND_VERSION, mend
from .lotmtl.runner import DEFAULT_LIMIT_WAIT, UNREACHABLE_WAIT, run_direct
from .lotmtl.stages import (clean_store, describe, label, make_stage, recheck_warnings, recount_terms,
                            restore_story)
from .lotmtl.store import TERM_ACTIVE, Store, Term
from .lotmtl.validate import CHECK_VERSION

log = logging.getLogger("translator")

CLAUDE_BIN = os.environ.get("CLAUDE_BIN", "claude")
HEARTBEAT = projects.ROOT / "worker.json"
IDLE = 10            # seconds between looks when there's nothing to do
SETUP_RETRY = 15 * 60
MAX_ATTEMPTS = 2     # a chapter that fails this often at a stage is skipped until Retry
# Tries, UNREACHABLE_WAIT apart, that can meet a fault at Claude's end at the same chapter before that
# chapter is skipped too: by then it may be the chapter that sets it off.
MAX_FAULTS = 12
# Chapters past the ones being translated whose names and terms are found (and given English)
# first. A name the extractor misses in one chapter is usually caught in a later one; finding it
# before the earlier chapter is translated saves translating that chapter again.
LOOKAHEAD = 30
EFFORT = {"extract": "low", "decide": "high", "summarize": "low", "translate": "medium"}
TASTE_TRIES = 3      # passages in a row that can fail before a round of the taste test ends early


class Stop(Exception):
    """The project was paused or deleted mid-step."""


class Limit(Exception):
    """Nothing can be asked for now. `error` is set when it's for lack of a connection, not of usage."""

    def __init__(self, e: RetryLater):
        lost = isinstance(e, UnreachableError)
        self.error = str(e) if lost else ""
        self.until = (e.reset_at or time.time() + DEFAULT_LIMIT_WAIT) + 60 if not lost \
            else time.time() + UNREACHABLE_WAIT


def english_title(project: dict) -> tuple[str, str]:
    if prompts.is_lotm(project["title"]):
        return "Lord of the Mysteries", "Cuttlefish That Loves Diving"
    return f"{project['title']} (English)", ""


class Run:
    """One project, with its store open while the worker lives."""

    def __init__(self, pid: str):
        self.id = pid
        self.dir = projects.ROOT / pid
        self.store = Store(str(self.dir / "lotm.sqlite"))
        self.status = projects.status(pid) or {}
        self.status.setdefault("log", [])
        self.status.setdefault("attempts", {})
        self.status.setdefault("errors", {})
        self.quiet: int | None = None   # project.json's mtime when the step last found nothing to do

    # ------------------------------------------------------------------ status

    def set(self, **kw) -> None:
        self.status.update(kw, updated=time.time())
        projects.write_json(self.dir / "status.json", self.status)

    def log(self, msg: str) -> None:
        msg = msg.strip()
        log.info("[%s] %s", self.id, msg)
        self.status["log"] = (self.status["log"] + [[time.time(), msg]])[-40:]
        self.set()

    def project(self) -> dict | None:
        return projects.load(self.id)

    def should_stop(self) -> bool:
        p = self.project()
        return not p or p.get("paused") or projects.taste_wanted(p)   # the reader is waiting for those

    def cfg(self, project: dict) -> Config:
        title, author = english_title(project)
        cfg = Config(root=str(self.dir), db="lotm.sqlite", title=title, title_zh=project["title"],
                     author=author)
        cfg.models["translate"] = project.get("model") if project.get("model") in projects.MODELS \
            else next(iter(projects.MODELS))
        cfg.effort = dict(EFFORT)
        cfg.polish, cfg.review = bool(project["polish"]), bool(project["review"])
        cfg.claude_bin, cfg.wait_on_limit, cfg.concurrency = CLAUDE_BIN, False, 1
        return cfg

    # ---------------------------------------------------------------- glossary

    def apply_edits(self) -> bool:
        """Apply the page's glossary edits. Returns whether there were any."""
        added = changed = False
        for path, e in projects.pending_edits(self.id):
            zh = str(e.get("zh", "")).strip()
            en = str(e.get("en", "")).strip()
            if zh and (e.get("reject") or en or "accept" in e):
                t = self.store.term(zh)
                if t is None:
                    t, added = Term(zh=zh, en=None, status="candidate"), True
                if e.get("reject"):
                    t.status, t.en = "rejected", None
                    self.log(f"glossary: {zh} rejected")
                else:
                    if en and en != t.en:
                        if t.en and t.en not in (t.avoid or []):
                            t.avoid = (t.avoid or []) + [t.en]   # the check then catches leftovers
                        t.en = en
                    if t.en:
                        t.status = "confirmed"
                    if "note" in e:
                        t.note = str(e["note"]).strip()
                    if "contextual" in e and e["contextual"] != (t.category == CONTEXTUAL):
                        t.category = CONTEXTUAL if e["contextual"] else "other"
                    if "accept" in e:
                        t.accept = [str(a).strip() for a in e["accept"] if str(a).strip()]
                    self.log(f"glossary: {zh} = {t.en}"
                             + (f" (also accepted: {', '.join(t.accept)})" if t.accept else ""))
                self.store.upsert_term(t)
                changed = True
            path.unlink(missing_ok=True)
        if added:
            recount_terms(self.store)
        if changed:
            self.quiet = None   # the glossary changed, so chapters may be stale again
        if changed or not (self.dir / "glossary.json").exists():
            self.write_glossary()
        return changed

    def write_glossary(self) -> None:
        terms = [t for t in self.store.terms(TERM_ACTIVE) if t.en]
        terms.sort(key=lambda t: (-t.freq, t.zh))
        projects.write_json(self.dir / "glossary.json", [
            {"zh": t.zh, "en": t.en, "status": t.status, "category": t.category, "note": t.note,
             "freq": t.freq, "review": t.review, "accept": t.accept or [],
             "contextual": t.category == CONTEXTUAL} for t in terms])
        self.set(glossary_notes=consistency_problems(terms))

    # -------------------------------------------------------------------- work

    def ingest(self, project: dict) -> bool:
        if self.store.chapters(kinds=("chapter", "extra", "note")):
            self.upgrade(project)
            return True
        src = books.BOOKS_DIR / project["book_id"] / "book.epub"
        if not src.exists():
            self.set(state="error", error="The source book is no longer in the library.")
            return False
        chapters = classify(read_epub(str(src)))
        if not any(c.kind == "chapter" for c in chapters):
            self.set(state="error", error="No Chinese chapters found in the source book.")
            return False
        self.store.replace_chapters(chapters)
        self.upgrade(project)
        story = [c for c in chapters if c.kind != "note"]
        self.log(f"read {len(story)} chapters from the source book")
        self.write_glossary()
        return True

    def upgrade(self, project: dict) -> None:
        """Bring the store up to date with this version of the translator: story once dropped as an
        author's note, the repair of a damaged source text, the cleaning out of its adverts, and the
        starting glossary. Each runs once per version, on a new project and on one begun before it. A
        term the reader set is never touched."""
        if self.store.meta("notes") != NOTES_VERSION:
            for c in restore_story(self.cfg(project), self.store):
                self.log(f"{label(c)}: put back text that had been left out as an author's note")
            self.store.set_meta("notes", NOTES_VERSION)
        if self.store.meta("mended") != MEND_VERSION:
            chapters = self.store.chapters(kinds=("chapter", "extra", "note"))
            fixed = mend(chapters)
            if fixed.lost or fixed.garbled:
                self.store.replace_chapters(chapters)
                self.log(f"the source file is damaged: marked {fixed.lost} lost characters and partly "
                         f"recovered {len(fixed.garbled)} garbled paragraphs")
            self.store.set_meta("mended", MEND_VERSION)
        if self.store.meta("cleaned") != CLEAN_VERSION:
            debris = clean_store(self.cfg(project), self.store)
            if debris:
                self.log(f"took website adverts and other debris out of the source: {len(debris.dropped)} "
                         f"paragraphs removed, {len(debris.trimmed)} trimmed")
            self.store.set_meta("cleaned", CLEAN_VERSION)
        if prompts.is_lotm(project["title"]):
            sig = hashlib.sha256(Path(SEED).read_bytes()).hexdigest()
            if self.store.meta("seeded") != sig:
                n = load_tsv(self.store, SEED, default_status="seed", keep=("confirmed",))
                recount_terms(self.store)
                self.store.set_meta("seeded", sig)
                self.log(f"starting glossary: {n} entries added or corrected")
                self.write_glossary()

    def targets(self, project: dict) -> list:
        target = project.get("target")
        chapters = self.store.chapters()
        last = max((c.seq for c in chapters if c.kind == "chapter" and c.gnum <= target), default=0) if target else 0
        return [c for c in chapters if not target or c.seq <= last]   # a prologue or interlude on the way counts

    def skipped(self, stage: str) -> set[int]:
        prefix = f"{stage}:"
        return {int(k[len(prefix):]) for k, n in self.status["attempts"].items()
                if k.startswith(prefix) and n >= MAX_ATTEMPTS}

    def run(self, stage, chapters: list, backend, what: str) -> None:
        skip = self.skipped(stage.name)
        chapters = [c for c in chapters if c.seq not in skip]
        if not chapters:
            return
        self.set(state="working", stage=stage.name, detail=what, error="", waiting_until=None)
        stats = run_direct(stage, chapters, backend, log=self.log, wait_on_limit=False,
                           should_stop=self.should_stop)
        if stats.later:
            if getattr(stats.later, "answered", False):
                key = f"{stage.name}:{stats.later_seq}"
                faults = self.status.setdefault("faults", {})
                faults[key] = faults.get(key, 0) + 1
                if faults[key] >= MAX_FAULTS:
                    self.status["attempts"][key], self.status["errors"][key] = MAX_ATTEMPTS, str(stats.later)
                self.set()
            raise Limit(stats.later)
        if stats.stopped:
            raise Stop()
        if stats.failed:
            still = {c.seq for c in stage.pending(chapters)}
            for c in chapters:
                if c.seq in still:
                    key = f"{stage.name}:{c.seq}"
                    self.status["attempts"][key] = self.status["attempts"].get(key, 0) + 1
                    prefix = f"{label(c)}: "
                    msg = next((f[len(prefix):] for f in stats.failed if f.startswith(prefix)), "")
                    self.status["errors"][key] = msg
            self.set()

    def step(self, backend) -> bool:
        """Take the project one chunk further. Returns False when it has nothing to do."""
        project = self.project()
        if not project:
            return False
        mtime = (self.dir / "project.json").stat().st_mtime_ns
        self.apply_edits()
        if projects.taste_wanted(project):
            self.taste(project, backend)
            return True
        if self.quiet == mtime:
            return False   # finished, and nothing has changed since
        if project.get("paused"):
            self.set(state="paused", detail="", waiting_until=None)
            return False
        if project.get("retry", 0) != self.status.get("retry_seen", 0):
            self.status["attempts"], self.status["errors"], self.status["faults"] = {}, {}, {}
            self.set(retry_seen=project.get("retry", 0), error="")
        if not self.ingest(project):
            return False
        self.recheck()

        cfg = self.cfg(project)
        chapters = self.targets(project)
        tr = make_stage("translate", cfg, self.store)
        tr.settle(chapters)
        done = self.store.outputs("translate")
        skip = self.skipped("translate")
        pending = [c for c in tr.pending(chapters) if c.seq not in skip]
        new = [c for c in pending if c.seq not in done][:projects.CHUNK]
        stale = [c for c in pending if c.seq in done][:projects.CHUNK]
        self.count(chapters, done, pending, skip)
        if not new and not stale:
            self.write_warnings(chapters)
            self.publish(project, cfg, force=False)
            self.set(state="done", stage="", detail="", waiting_until=None)
            self.quiet = mtime
            return False

        work = sorted(new + stale, key=lambda c: c.seq)   # each chapter follows on from the last
        upto = max(c.seq for c in work)
        scope = [c for c in chapters if c.seq <= upto]
        ahead = scope + [c for c in chapters if c.seq > upto][:LOOKAHEAD]
        span = f"{label(new[0])} to {label(new[-1])}" if new else f"{len(stale)} chapter(s) to bring up to date"

        self.describe(cfg, backend)
        ex = make_stage("extract", cfg, self.store)
        self.run(ex, ex.pending(ahead), backend, f"Finding names and terms (up to {label(ahead[-1])})")
        self.decide(cfg, backend)
        sm = make_stage("summarize", cfg, self.store)
        sm.settle(scope)
        self.run(sm, sm.pending(scope), backend, f"Summarizing ({span})")
        tr = make_stage("translate", cfg, self.store)   # sees the newly decided terms
        tr.settle(work)
        tr.style = lambda ch: taste.guidance(*projects.judged(self.id), ch.seq, projects.STYLE)
        self.run(tr, tr.pending(work), backend, f"Translating {span}")
        self.write_warnings(chapters)
        self.publish(project, cfg, force=False)
        return True

    def describe(self, cfg: Config, backend) -> None:
        """Have the model describe the book for the prompts, once (Lord of the Mysteries has its own)."""
        try:
            if not self.store.meta("about") and (about := describe(cfg, self.store, backend)):
                self.log(f"the book: {about}")
        except RetryLater as e:
            raise Limit(e)
        except ModelError as e:
            self.log(f"describing the book failed: {e}")   # tried again next chunk

    def decide(self, cfg: Config, backend) -> None:
        if self.should_stop():
            raise Stop()
        waiting = [t for t in self.store.terms(["candidate"]) if t.freq >= 2]
        self.set(state="working", stage="decide",
                 detail=f"Choosing English for {len(waiting)} new term(s)" if waiting else "Checking the glossary")
        decided = 0
        try:
            if waiting:
                decided = decide(cfg, self.store, backend, log=self.log).decided
            looked = audit(cfg, self.store, backend)   # no requests when there's nothing new to ask
            for line in looked.renamed:
                self.log(f"glossary: {line}")
            if looked.contextual:
                self.log(f"glossary: also ordinary words, so no longer insisted on: {', '.join(looked.contextual)}")
        except RetryLater as e:
            raise Limit(e)
        except ModelError as e:
            self.log(f"glossary decisions failed: {e}")   # tried again next chunk
            return
        finally:
            self.write_glossary()
        if decided:
            self.log(f"{decided} new glossary entr{'y' if decided == 1 else 'ies'}")

    # -------------------------------------------------------------- taste test

    def taste(self, project: dict, backend) -> None:
        """Make the next pair of passages for the reader to choose between, or end the round. Works
        while the project is paused: the reader asked for it."""
        data, asked = projects.taste(self.id), project["taste"]

        def save(**kw) -> None:
            projects.write_json(self.dir / "taste.json", {**data, **kw})

        def end(error: str = "") -> None:
            save(done=asked, error=error, failed=0)
            self.log("taste test: " + (error or "the passages are ready"))

        have = sum(p["round"] == asked for p in data["pairs"])
        if have >= projects.TASTE_ROUND:
            return end()
        if not self.ingest(project):
            return end("The source book couldn't be read.")
        chapters = self.readable()
        if not chapters:
            return end("Translate a chapter or two first, so there are passages to choose from.")
        found = taste.choose(chapters, data["pairs"], random.Random())
        if not found:
            return end("No more passages to choose from. Translate or read a few more chapters first.")
        ch, first, last = found
        self.set(state="working", stage="taste", error="", waiting_until=None,
                 detail=f"Writing passages for the taste test ({have + 1} of {projects.TASTE_ROUND})")
        cfg = self.cfg(project)
        sides = list(taste.STYLES)
        random.shuffle(sides)
        stage = make_stage("translate", cfg, self.store)
        work = [(stage.prepare(ch, style=taste.STYLES[name]), []) for name in sides]
        try:
            with ThreadPoolExecutor(2) as pool:
                a, b = pool.map(lambda w: stage.passage(w[0], first, last, backend, w[1]), work)
            if a == b:
                raise ModelError("both versions came out the same")
        except RetryLater as e:
            raise Limit(e)
        except BackendSetupError:
            raise
        except ModelError as e:
            failed = data.get("failed", 0) + 1
            self.log(f"taste test: a passage from {label(ch)} was dropped: {e}")
            if failed >= TASTE_TRIES:
                return end("The passages kept failing, so this round stopped early.")
            return save(failed=failed)
        finally:
            for _, usage in work:
                for u in usage:
                    self.store.log_usage("taste", stage.model, u, batch=False)
        zh = ([ch.title] + ch.paras)[first:last + 1]
        data["pairs"].append({
            "id": f"{asked}-{have + 1}", "round": asked, "seq": ch.seq, "label": label(ch),
            "first": first, "last": last, "zh": zh, "a": taste.printed(zh, a), "b": taste.printed(zh, b),
            "a_is": sides[0], "b_is": sides[1]})
        save(failed=0)

    def readable(self) -> list:
        """Translated chapters with their English to take passages from: the ones before the
        reader's place in the English book, so nothing is given away, or the first ten."""
        done = self.store.outputs("translate")
        ready = [(c, json.loads(done[c.seq]["data"])["paras"]) for c in self.store.chapters() if c.seq in done]
        book_id = self.status.get("book_id")
        book = (book_id and books.load_book(book_id)) or {"chapters": []}
        place = books.read_json(books.BOOKS_DIR / str(book_id) / "progress.json", {}).get("chapter", 0)
        passed = [re.match(r"Chapter (\d+)", c["title"]) for c in book["chapters"][:place + 1]]
        at = max((int(m[1]) for m in passed if m), default=0)
        behind = [r for r in ready if r[0].kind == "chapter" and r[0].gnum < at]
        return behind if len(behind) >= 3 else ready[:10]

    def recheck(self) -> None:
        """Recompute saved warnings when the checks or the glossary changed since they were
        made (accepting a form, say). No model calls, and nothing is translated again."""
        terms = sorted((t.zh, t.en or "", t.status, t.category, tuple(t.accept or [])) for t in self.store.terms(TERM_ACTIVE))
        sig = hashlib.sha256(repr((CHECK_VERSION, terms)).encode()).hexdigest()
        if sig == self.status.get("checked_with"):
            return
        n = recheck_warnings(self.store)
        if n:
            self.log(f"warnings rechecked: {n} chapter(s) changed")
        self.set(checked_with=sig)

    def write_warnings(self, chapters) -> None:
        """What the checks still flagged in each translated chapter, for the page."""
        done = self.store.outputs("translate")
        found = []
        for c in chapters:
            if c.seq in done:
                data = json.loads(done[c.seq]["data"])
                if data.get("warnings"):
                    found.append({"seq": c.seq, "label": label(c), "title": c.title,
                                  "warnings": data["warnings"], "retried": data.get("retried", False)})
        projects.write_json(self.dir / "warnings.json", found)
        self.set(warned=len(found), warnings=sum(len(f["warnings"]) for f in found))

    def count(self, chapters, done, pending, skip) -> None:
        stale = sum(1 for c in pending if c.seq in done)
        failed = [{"seq": c.seq, "label": label(c), "error": self.status["errors"].get(f"translate:{c.seq}", "")}
                  for c in chapters if c.seq in skip]
        self.set(chapters=len(chapters), translated=sum(1 for c in chapters if c.seq in done),
                 stale=stale, failed=failed)

    def publish(self, project: dict, cfg: Config, force: bool) -> None:
        """Rebuild the English EPUB and put it in the owner's library, if anything changed."""
        done = self.store.outputs("translate")
        everything = self.store.chapters()
        seqs = [c.seq for c in everything if c.seq in done]
        if not seqs:
            return
        terms = sorted((t.zh, t.en or "") for t in self.store.terms(TERM_ACTIVE))
        total = len(self.targets(project))
        sig = hashlib.sha256(repr((EXPORT_VERSION, [(s, done[s]["key"]) for s in seqs], terms,
                                   total)).encode()).hexdigest()
        book_id = self.status.get("book_id")
        alive = book_id and books.book_dir(book_id)
        if alive and sig == self.status.get("published_sig") and not force:
            return
        title = cfg.title if len(seqs) >= len(everything) else \
            f"{cfg.title} (translated {len(seqs)} of {len(everything)})"
        path = self.dir / ".english.epub"
        write_epub(self.store, str(path), seqs, title=title, author=cfg.author)
        data = path.read_bytes()
        path.unlink(missing_ok=True)
        if not (alive and epub.update(book_id, data)):
            book_id = epub.save(data, project["owner"])
        self.set(book_id=book_id, published=time.time(), published_count=len(seqs), published_sig=sig)
        self.log(f"library copy updated: {len(seqs)} chapter(s)")


class Worker:
    def __init__(self, backend):
        self.backend = backend
        self.runs: dict[str, Run] = {}
        self.broken: dict[str, int] = {}   # project -> project.json mtime when it last crashed

    def run_for(self, pid: str) -> Run:
        if pid not in self.runs:
            self.runs[pid] = Run(pid)
        return self.runs[pid]

    def clean_up(self) -> None:
        """Remove deleted projects. Their English books stay in the library."""
        if not projects.ROOT.exists():
            return
        for path in projects.ROOT.iterdir():
            p = projects.ID_RE.match(path.name) and projects.read_json(path / "project.json")
            if p and p.get("deleted"):
                run = self.runs.pop(path.name, None)
                if run:
                    run.store.conn.close()
                shutil.rmtree(path, ignore_errors=True)
                log.info("removed project %s", path.name)

    def signature(self) -> tuple:
        """Changes when the page changes any project (pause, resume, retry, a new project)."""
        if not projects.ROOT.exists():
            return ()
        return tuple(sorted((p.name, (p / "project.json").stat().st_mtime_ns)
                            for p in projects.ROOT.iterdir() if (p / "project.json").exists()))

    def once(self) -> bool:
        """One step of the oldest project with work. Returns False if there was none."""
        self.clean_up()
        # A taste test first, since someone is waiting for it; then the oldest.
        for project in sorted(projects.all_projects(), key=lambda p: not projects.taste_wanted(p)):
            pid = project["id"]
            mtime = (projects.ROOT / pid / "project.json").stat().st_mtime_ns
            if self.broken.get(pid) == mtime:
                continue   # skipped until the page changes it (Retry, say)
            run = self.run_for(pid)
            try:
                if run.step(self.backend):
                    return True
            except Stop:
                return True   # the next pass shows it paused, or removes it
            except (Limit, BackendSetupError):
                raise
            except Exception as e:
                log.exception("project %s failed", pid)
                self.broken[pid] = mtime
                run.set(state="error", error=f"{type(e).__name__}: {e}", waiting_until=None)
        return False

    def wait(self, until: float, state: str, error: str = "") -> None:
        """Sleep until `until`, keeping the page's view current. A change on the page (Retry,
        say) ends the wait early."""
        start = self.signature()
        while time.time() < until:
            for project in projects.all_projects():
                run = self.run_for(project["id"])
                run.apply_edits()
                if project.get("paused") and not projects.taste_wanted(project):
                    run.set(state="paused", waiting_until=None)
                elif run.status.get("state") != state or run.status.get("waiting_until") != until:
                    run.set(state=state, waiting_until=until, error=error)
            time.sleep(IDLE)
            if self.signature() != start:
                return

    def forever(self) -> None:
        while True:
            try:
                if not self.once():
                    time.sleep(IDLE)
            except Limit as e:
                log.info("%s; waiting until %s", e.error or "usage limit", time.strftime("%H:%M", time.localtime(e.until)))
                self.wait(e.until, "waiting", e.error)
            except BackendSetupError as e:
                msg = str(e)
                if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
                    msg += " (CLAUDE_CODE_OAUTH_TOKEN isn't set in .env on the server)"
                log.error("Claude Code isn't usable: %s", msg)
                self.wait(time.time() + SETUP_RETRY, "error", msg)
            except Exception:
                log.exception("translator step failed")
                time.sleep(60)


def heartbeat() -> None:
    while True:
        try:
            projects.ROOT.mkdir(parents=True, exist_ok=True)
            projects.write_json(HEARTBEAT, {"heartbeat": time.time()})
        except OSError:
            log.exception("couldn't write the heartbeat")
        time.sleep(30)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    threading.Thread(target=heartbeat, name="heartbeat", daemon=True).start()
    Worker(ClaudeCodeBackend(CLAUDE_BIN, timeout=1800)).forever()


if __name__ == "__main__":
    main()
