"""The translator's page, /books/translate: start, pause and steer translations from a phone.

It needs both the books username and the serials password, since every chapter spends the site
owner's Claude plan: without SERIALS_PASSWORD set it refuses everyone. The work happens in the
translator service (worker.py); this side only reads and writes the files projects.py describes.
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import auth
from ..books import pages as book_pages
from ..books import store as books
from ..books.routes import current_user
from ..serials import page as serials_page
from . import page, projects
from .lotmtl import taste
from .lotmtl.textutil import has_cjk

router = APIRouter(prefix="/books/translate", include_in_schema=False)
WORKER_GONE = 120  # seconds without a heartbeat before the page says the service is down


def allowed(request: Request) -> bool:
    return bool(auth.PASSWORD) and auth.authorized(request)


def require(request: Request) -> str:
    user = current_user(request)
    if not user or not allowed(request):
        raise HTTPException(401, "Not signed in")
    return user


def _json(data, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=auth.PRIVATE_HEADERS)


def _page(request: Request, path: str, body) -> HTMLResponse:
    """A page behind both gates; body(user) is its HTML."""
    if not current_user(request):
        return HTMLResponse(book_pages.login(path), status_code=401, headers=auth.PRIVATE_HEADERS)
    if not auth.PASSWORD:
        return HTMLResponse(page.unavailable(), status_code=403, headers=auth.PRIVATE_HEADERS)
    if not auth.authorized(request):
        return HTMLResponse(serials_page.render_login(next_path=path), status_code=401,
                            headers=auth.PRIVATE_HEADERS)
    return HTMLResponse(body(current_user(request)), headers=auth.PRIVATE_HEADERS)


@router.get("")
def translate_page(request: Request):
    return _page(request, "/books/translate", page.render)


@router.get("/taste/{pid}")
def taste_page(pid: str, request: Request):
    # An unknown translation gets the page too; its script shows the API's answer.
    path = f"/books/translate/taste/{pid}" if projects.ID_RE.match(pid) else "/books/translate"
    return _page(request, path, lambda user: page.taste_test(user, pid))


def _own(pid: str, user: str) -> dict:
    project = projects.load(pid)
    if not project or project.get("owner") != user:
        raise HTTPException(404, "No such translation")
    return project


def _view(project: dict) -> dict:
    status = projects.status(project["id"])
    edits = len(projects.pending_edits(project["id"]))
    book_id = status.get("book_id")
    english = book_id and books.load_book(book_id)
    return {
        **{k: project.get(k) for k in ("id", "book_id", "title", "created", "paused", "target", "model", "polish", "review")},
        "status": {k: status.get(k) for k in (
            "state", "stage", "detail", "error", "waiting_until", "chapters", "translated", "stale",
            "failed", "published", "published_count", "log", "updated", "warned", "warnings",
            "glossary_notes")},
        "english": {"id": book_id, "rev": english.get("rev", 0)} if english else None,
        "pending_edits": edits,
    }


@router.get("/api/state")
def state(user: str = Depends(require)):
    mine = projects.all_projects(user)
    # Not offered: the English books, and books already being translated.
    taken = {projects.status(p["id"]).get("book_id") for p in mine} | {p["book_id"] for p in mine}
    beat = (projects.read_json(projects.ROOT / "worker.json") or {}).get("heartbeat", 0)
    return _json({
        "worker": time.time() - beat < WORKER_GONE,
        "models": projects.MODELS,
        "projects": [_view(p) for p in mine],
        # Books that could be translated: the reader's own, Chinese-titled first.
        "books": sorted(
            ({"id": b["id"], "title": b["title"], "chinese": has_cjk(b["title"])}
             for b in books.list_books(user) if b["id"] not in taken),
            key=lambda b: not b["chinese"]),
    })


def _settings(project: dict, body: dict) -> None:
    """Put the settings in a request into a project (not saved here)."""
    if "target" in body:
        target = body["target"]
        if target in (None, "", 0):
            project["target"] = None
        else:
            try:
                project["target"] = max(1, int(target))
            except (TypeError, ValueError):
                raise HTTPException(400, "The last chapter should be a number")
    if "model" in body:
        if body["model"] not in projects.MODELS:
            raise HTTPException(400, "Unknown model")
        project["model"] = body["model"]
    for switch in ("polish", "review"):
        if switch in body:
            project[switch] = bool(body[switch])


@router.post("/api/projects")
async def create(request: Request, user: str = Depends(require)):
    body = await request.json()
    book = books.load_book(str(body.get("book_id", "")))
    if not book or book.get("owner") != user:
        raise HTTPException(404, "No such book")
    if any(p["book_id"] == book["id"] for p in projects.all_projects(user)):
        raise HTTPException(409, "That book is already being translated")
    chosen: dict = {}
    _settings(chosen, body)   # refused before anything starts
    project = projects.create(user, book["id"], book["title"], **chosen)
    return _json(_view(project), 201)


@router.post("/api/projects/{pid}")
async def change(pid: str, request: Request, user: str = Depends(require)):
    project = _own(pid, user)
    body = await request.json()
    if "paused" in body:
        project["paused"] = bool(body["paused"])
    _settings(project, body)
    if body.get("retry"):
        project["retry"] = project.get("retry", 0) + 1
    projects.save(project)
    return _json(_view(project))


@router.delete("/api/projects/{pid}")
def delete(pid: str, user: str = Depends(require)):
    project = _own(pid, user)
    project["deleted"] = True   # the worker stops it and removes the folder
    projects.save(project)
    return _json({"ok": True})


@router.get("/api/projects/{pid}/warnings")
def warnings(pid: str, user: str = Depends(require)):
    _own(pid, user)
    return _json(projects.warnings(pid))


STYLE_NAMES = {"closer": "Closer to the Chinese", "freer": "More natural English"}


def _taste(project: dict) -> dict:
    """The taste test as the page may see it: which version is which only once every pair is judged."""
    pid = project["id"]
    pairs, picks = projects.judged(pid)
    pairs = [p for p in pairs if p["a_is"] in STYLE_NAMES]   # not the model pairs it once had
    status, wanted, asked = projects.status(pid), projects.taste_wanted(project), project.get("taste", 0)
    to_come = projects.TASTE_ROUND - sum(p["round"] == asked for p in projects.taste(pid)["pairs"]) if wanted else 0
    view = {
        "title": project["title"], "round": projects.TASTE_ROUND, "making": wanted, "expected": len(pairs) + to_come,
        "error": projects.taste(pid)["error"] if asked and not wanted else "",
        "stuck": {k: status.get(k) for k in ("state", "error", "waiting_until")}
        if wanted and status.get("state") in ("waiting", "error") else None,
        "pairs": [{k: p[k] for k in ("id", "label", "a", "b")} | {"pick": picks.get(p["id"])} for p in pairs],
        "results": None,
    }
    if pairs and not wanted and all(p["id"] in picks for p in pairs):
        count = taste.tally(pairs, picks)
        won = taste.winner(count)
        view["results"] = {"same": count.pop("same"), "winner": won and STYLE_NAMES[won],
                           "using": STYLE_NAMES[won or projects.STYLE],
                           "counts": {STYLE_NAMES[k]: n for k, n in count.items()}}
        for shown, p in zip(view["pairs"], pairs):
            shown.update(a_is=STYLE_NAMES[p["a_is"]], b_is=STYLE_NAMES[p["b_is"]])
    return view


@router.get("/api/projects/{pid}/taste")
def taste_state(pid: str, user: str = Depends(require)):
    return _json(_taste(_own(pid, user)))


@router.post("/api/projects/{pid}/taste")
async def taste_change(pid: str, request: Request, user: str = Depends(require)):
    """One of: {"id", "pick": a | b | same, "why"}, {"undo": id}, {"more": true}, {"forget": true}."""
    project = _own(pid, user)
    body = await request.json()
    view, made = _taste(project), projects.picks(pid)
    if body.get("more"):
        if view["making"] or (view["pairs"] and not view["results"]):
            raise HTTPException(409, "Finish the passages you have first")
        project["taste"] = projects.taste(pid)["done"] + 1
        projects.save(project)
        return _json(_taste(project))
    if body.get("forget"):
        made["retired"] += list(made["picks"])
        made["picks"] = {}
    elif "undo" in body:
        if view["results"]:
            raise HTTPException(409, "You've seen which was which, so these picks are final")
        made["picks"].pop(str(body["undo"]), None)
    else:
        if body.get("id") not in {p["id"] for p in view["pairs"]} or body.get("pick") not in ("a", "b", "same"):
            raise HTTPException(400, "No such passage")
        if view["results"]:
            raise HTTPException(409, "You've seen which was which, so these picks are final")
        why = " ".join(str(body.get("why") or "").split())[:200]
        made["picks"][body["id"]] = {"pick": body["pick"], "why": why}
    projects.write_json(projects.ROOT / pid / "picks.json", made)
    return _json(_taste(project))


@router.get("/api/projects/{pid}/glossary")
def glossary(pid: str, user: str = Depends(require)):
    _own(pid, user)
    return _json(projects.glossary(pid))


@router.post("/api/projects/{pid}/glossary")
async def edit_glossary(pid: str, request: Request, user: str = Depends(require)):
    _own(pid, user)
    body = await request.json()
    zh = str(body.get("zh", "")).strip()
    en = str(body.get("en", "")).strip()
    if not zh or len(zh) > 60 or not has_cjk(zh):
        raise HTTPException(400, "The Chinese term is missing")
    if body.get("reject"):
        edit = {"zh": zh, "reject": True}
    elif en and len(en) <= 120:
        edit = {"zh": zh, "en": en}
        if "note" in body:
            edit["note"] = str(body["note"]).strip()[:300]
        if "contextual" in body:
            edit["contextual"] = bool(body["contextual"])   # also an ordinary word: don't insist
        if "accept" in body:
            # Other forms the check counts as this rendering (pence for penny).
            accept = body["accept"]
            if isinstance(accept, str):
                accept = accept.split(",")
            if not isinstance(accept, list):
                raise HTTPException(400, "Accepted forms should be a list")
            accept = [str(a).strip() for a in accept if str(a).strip()]
            if len(accept) > 10 or any(len(a) > 60 for a in accept):
                raise HTTPException(400, "Up to ten accepted forms, each up to 60 characters")
            edit["accept"] = accept
    else:
        raise HTTPException(400, "The English is missing")
    projects.add_edit(pid, edit)
    return _json({"ok": True, "pending_edits": len(projects.pending_edits(pid))})

