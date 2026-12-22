"""On-disk layout shared by the web app and the TTS worker (stdlib only, so the worker image stays small).

data/books/
  priority.json          chapter the reader asked to listen to; the worker does it first
  worker.json            what the worker is generating right now
  import-keys.json       each reader's key for the import bookmark (see import_key)
  <id>/book.json         metadata (including the uploader's username, "owner"), chapter list, table of contents;
                         "source" is the story link of an imported book, and "rev" counts its updates
  <id>/book.epub         the original upload
  <id>/progress.json     reading position
  <id>/narrate           present once someone asks for the audiobook; the worker narrates only these
  <id>/narrate_from      the chapter number the audiobook starts at (absent: the first); earlier ones are skipped
  <id>/voice             the narrator chosen for the audiobook (absent: DEFAULT_VOICE)
  <id>/chapters/<n>.html reader markup; every spoken block carries data-s="<segment>"
  <id>/chapters/<n>.json the text of each segment, in order
  <id>/audio/<n>.mp3     narration for chapter n
  <id>/audio/<n>.json    {"starts": [segment start seconds], "duration": seconds}; written last, marks n done
  <id>/audio/.<n>.mp3.tmp, <n>.partial.json   chapter n while it's being narrated (playable as it grows)
  voices/<voice>-<key>.mp3   a short sample of each narrator, made by the worker; key hashes SAMPLE_TEXT
"""

import hashlib
import json
import os
import re
import secrets
import threading
from pathlib import Path

BOOKS_DIR = Path(os.environ.get("BOOKS_DIR", "/app/data/books"))
PRIORITY = BOOKS_DIR / "priority.json"
WORKER = BOOKS_DIR / "worker.json"
IMPORT_KEYS = BOOKS_DIR / "import-keys.json"  # username -> key
_keys_lock = threading.Lock()
NARRATE = "narrate"
NARRATE_FROM = "narrate_from"
VOICE_FILE = "voice"
ID_RE = re.compile(r"^[0-9a-f]{12}$")

# The Kokoro narrators on offer (the better-rated English voices), in the order the picker shows them.
VOICES = [
    {"id": "am_michael", "name": "Michael", "accent": "American", "about": "Warm, steady male voice"},
    {"id": "am_fenrir", "name": "Fenrir", "accent": "American", "about": "Deeper, firmer male voice"},
    {"id": "am_puck", "name": "Puck", "accent": "American", "about": "Lively, expressive male voice"},
    {"id": "af_heart", "name": "Heart", "accent": "American", "about": "Clear, warm female voice"},
    {"id": "af_bella", "name": "Bella", "accent": "American", "about": "Bright, expressive female voice"},
    {"id": "af_nicole", "name": "Nicole", "accent": "American", "about": "Soft, close, almost whispered"},
    {"id": "af_sarah", "name": "Sarah", "accent": "American", "about": "Calm, even female voice"},
    {"id": "bm_george", "name": "George", "accent": "British", "about": "Deep, measured male voice"},
    {"id": "bm_fable", "name": "Fable", "accent": "British", "about": "Storyteller's male voice"},
    {"id": "bf_emma", "name": "Emma", "accent": "British", "about": "Clear, gentle female voice"},
    {"id": "bf_isabella", "name": "Isabella", "accent": "British", "about": "Smooth, poised female voice"},
]
VOICE_IDS = {v["id"] for v in VOICES}
DEFAULT_VOICE = os.environ.get("TTS_VOICE", "am_michael")
if DEFAULT_VOICE not in VOICE_IDS:
    DEFAULT_VOICE = "am_michael"
SAMPLES_DIR = BOOKS_DIR / "voices"
SAMPLE_TEXT = (
    "The rain had stopped by the time she reached the bridge. Below, the river ran high and brown, "
    "carrying the last of the autumn leaves toward the sea. \"Well,\" she said quietly, \"here we are.\""
)
SAMPLE_KEY = hashlib.sha1(SAMPLE_TEXT.encode()).hexdigest()[:8]


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def write_text(path: Path, text: str) -> None:
    """Replace a file in one step, so a reader never sees half of it."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def write_json(path: Path, data) -> None:
    write_text(path, json.dumps(data))


def import_key(user: str) -> str:
    """The key in a reader's import bookmark, which runs on other sites' pages: it can add stories to
    their library and nothing else, unlike the username, which opens it."""
    with _keys_lock:
        keys = read_json(IMPORT_KEYS, {})
        if user not in keys:
            keys[user] = secrets.token_urlsafe(18)
            BOOKS_DIR.mkdir(parents=True, exist_ok=True)
            write_json(IMPORT_KEYS, keys)
        return keys[user]


def import_user(key) -> str | None:
    """Whose import bookmark carries this key."""
    return next((user for user, k in read_json(IMPORT_KEYS, {}).items() if k == key), None)


def book_dir(book_id: str) -> Path | None:
    if not ID_RE.match(book_id):
        return None
    path = BOOKS_DIR / book_id
    return path if (path / "book.json").exists() else None


def load_book(book_id: str) -> dict | None:
    path = book_dir(book_id)
    return read_json(path / "book.json") if path else None


def list_books(owner: str | None = None) -> list[dict]:
    """All books, or one user's, newest upload first."""
    if not BOOKS_DIR.exists():
        return []
    books = [read_json(p / "book.json") for p in BOOKS_DIR.iterdir() if ID_RE.match(p.name)]
    books = [b for b in books if b and (owner is None or b.get("owner") == owner)]
    return sorted(books, key=lambda b: b["added"], reverse=True)


def narration_requested(book_id: str) -> bool:
    return (BOOKS_DIR / book_id / NARRATE).exists()


def narrate_from(book_id: str) -> int:
    """The chapter the audiobook starts at. It outlasts stopping, so resuming carries on from there."""
    try:
        return max(0, int((BOOKS_DIR / book_id / NARRATE_FROM).read_text()))
    except (OSError, ValueError):
        return 0


def set_narrate_from(book_id: str, n: int) -> None:
    path = BOOKS_DIR / book_id / NARRATE_FROM
    if n > 0:
        write_text(path, str(n))
    else:
        path.unlink(missing_ok=True)


def voice(book_id: str) -> str:
    """The book's narrator. Changing it throws away what was narrated in the old one."""
    try:
        chosen = (BOOKS_DIR / book_id / VOICE_FILE).read_text().strip()
    except OSError:
        return DEFAULT_VOICE
    return chosen if chosen in VOICE_IDS else DEFAULT_VOICE


def set_voice(book_id: str, chosen: str) -> None:
    write_text(BOOKS_DIR / book_id / VOICE_FILE, chosen)


def voice_lang(chosen: str) -> str:
    """Kokoro's language for a voice: British voices start with b."""
    return "en-gb" if chosen.startswith("b") else "en-us"


def sample_path(chosen: str) -> Path:
    return SAMPLES_DIR / f"{chosen}-{SAMPLE_KEY}.mp3"


def partial_paths(folder: Path, n: int) -> tuple[Path, Path]:
    """The MP3 of a chapter still being narrated, and the record of how much of it is written."""
    return folder / "audio" / f".{n}.mp3.tmp", folder / "audio" / f"{n}.partial.json"


def audio_done(book_id: str) -> set[int]:
    audio = BOOKS_DIR / book_id / "audio"
    if not audio.exists():
        return set()
    return {int(p.stem) for p in audio.glob("*.json") if p.stem.isdigit()}
