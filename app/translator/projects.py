"""Translation projects on disk, shared by the web routes and the worker.

Each project is a folder under data/translator/<id>/:

  project.json   what the reader asked for: the source book, pause, how far, which model.
                 Only the web side writes it.
  status.json    what the worker is doing. Only the worker writes it.
  glossary.json  the glossary as the worker last saw it, for the page to show.
  warnings.json  what the checks still flagged in each translated chapter, for the page.
  taste.json     the taste test's pairs of passages, with which version is which. Only the worker
                 writes it; the web side must not show what is which before a pick.
  picks.json     the reader's picks: {"picks": {pair id: {"pick", "why"}}, "retired": [pair ids no
                 longer shown or counted]}. Only the web side writes it.
  edits/         glossary changes from the page, one JSON file each, waiting for the worker.
  lotm.sqlite    the translator's own store (chapters, glossary, outputs). Only the worker
                 opens it, so the two containers never share a SQLite file.

The English book the worker publishes is an ordinary library book owned by the project's owner;
status.json names it.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path

ROOT = Path(os.environ.get("TRANSLATOR_DIR", "/app/data/translator"))
ID_RE = re.compile(r"^[0-9a-f]{10}$")

# Models the page offers for the translate stage, which is most of the work. The other
# stages stay on the default (the first).
MODELS = {
    "claude-opus-5-5": "Opus 5.5",
    "claude-opus-5-6": "Opus 5.6",
    "claude-sonnet-5-5": "Sonnet 5.5",
    "claude-haiku-5-5": "Haiku 5.5",
}
STYLE = "freer"    # a key of lotmtl.taste.STYLES: how to write until the reader's picks clearly favor another
TASTE_ROUND = 10   # pairs made each time the reader asks (project.json counts the asks in "taste")
CHUNK = 10  # chapters taken through every stage before the library copy is updated


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    """Replace a file in one step, so the other container never reads half of it."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, path)


def folder(pid: str) -> Path | None:
    if not ID_RE.match(pid or ""):
        return None
    path = ROOT / pid
    return path if (path / "project.json").exists() else None


def _defaults(project: dict | None) -> dict | None:
    """Translations begun before the polish existed get it, and the meaning check with it, as new
    ones do. Once the page has saved either switch, project.json says which are on."""
    if project and "polish" not in project:
        project["polish"] = project["review"] = True
    return project


def load(pid: str) -> dict | None:
    path = folder(pid)
    project = _defaults(path and read_json(path / "project.json"))
    return project if project and not project.get("deleted") else None


def save(project: dict) -> None:
    write_json(ROOT / project["id"] / "project.json", project)


def create(owner: str, book_id: str, title: str, **settings) -> dict:
    pid = secrets.token_hex(5)
    (ROOT / pid / "edits").mkdir(parents=True)
    project = {
        "id": pid, "owner": owner, "book_id": book_id, "title": title, "created": time.time(),
        "paused": False, "deleted": False, "target": None, "model": next(iter(MODELS)), "retry": 0,
        "polish": True, "review": True, **settings,
    }
    save(project)
    return project


def all_projects(owner: str | None = None) -> list[dict]:
    """Live projects, oldest first (the worker serves them in that order)."""
    if not ROOT.exists():
        return []
    found = []
    for path in ROOT.iterdir():
        project = _defaults(ID_RE.match(path.name) and read_json(path / "project.json"))
        if project and not project.get("deleted") and owner in (None, project.get("owner")):
            found.append(project)
    return sorted(found, key=lambda p: p["created"])


def status(pid: str) -> dict:
    return read_json(ROOT / pid / "status.json", {})


def glossary(pid: str) -> list[dict]:
    return read_json(ROOT / pid / "glossary.json", [])


def warnings(pid: str) -> list[dict]:
    return read_json(ROOT / pid / "warnings.json", [])


def taste(pid: str) -> dict:
    """"done" is the last ask the worker finished with, "error" why it stopped short."""
    return {"done": 0, "pairs": [], "error": "", **read_json(ROOT / pid / "taste.json", {})}


def taste_wanted(project: dict) -> bool:
    return project.get("taste", 0) > taste(project["id"])["done"]


def picks(pid: str) -> dict:
    return {"picks": {}, "retired": [], **read_json(ROOT / pid / "picks.json", {})}


def judged(pid: str) -> tuple[list[dict], dict[str, dict]]:
    """The taste test's live pairs and the picks made among them."""
    made = picks(pid)
    pairs = [p for p in taste(pid)["pairs"] if p["id"] not in made["retired"]]
    return pairs, made["picks"]


def add_edit(pid: str, edit: dict) -> None:
    edits = ROOT / pid / "edits"
    edits.mkdir(exist_ok=True)
    write_json(edits / f"{time.time_ns()}.json", edit)


def pending_edits(pid: str) -> list[tuple[Path, dict]]:
    edits = ROOT / pid / "edits"
    if not edits.exists():
        return []
    paths = sorted(p for p in edits.glob("*.json") if not p.name.startswith("."))
    return [(p, e) for p in paths if (e := read_json(p))]
