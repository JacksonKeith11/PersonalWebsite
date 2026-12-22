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


@router.get("")
def translate_page(request: Request):
    path = "/books/translate"
    if not current_user(request):
        return HTMLResponse(book_pages.login(path), status_code=401, headers=auth.PRIVATE_HEADERS)
    if not auth.PASSWORD:
        return HTMLResponse(page.unavailable(), status_code=403, headers=auth.PRIVATE_HEADERS)
    if not auth.authorized(request):
        return HTMLResponse(serials_page.render_login(next_path=path), status_code=401,
                            headers=auth.PRIVATE_HEADERS)
    return HTMLResponse(page.render(current_user(request)), headers=auth.PRIVATE_HEADERS)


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


@router.post("/api/projects")
async def create(request: Request, user: str = Depends(require)):
    body = await request.json()
    book = books.load_book(str(body.get("book_id", "")))
    if not book or book.get("owner") != user:
        raise HTTPException(404, "No such book")
    if any(p["book_id"] == book["id"] for p in projects.all_projects(user)):
        raise HTTPException(409, "That book is already being translated")
    project = projects.create(user, book["id"], book["title"])
    return _json(_view(project), 201)


@router.post("/api/projects/{pid}")
async def change(pid: str, request: Request, user: str = Depends(require)):
    project = _own(pid, user)
    body = await request.json()
    if "paused" in body:
        project["paused"] = bool(body["paused"])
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

