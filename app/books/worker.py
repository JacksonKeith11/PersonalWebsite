"""Narrates every uploaded book with Kokoro, one chapter MP3 at a time.

Runs in its own container (see Dockerfile.tts). Only books someone asked to narrate (Make
audiobook, or pressing listen) are done, from their start chapter (`narrate_from`) to the end.
Order of work: the chapter someone pressed listen on and the rest of that book, then the newest
request first. Each book is read in the narrator chosen for it (`voice`); before any of that, the
worker records a short sample of every narrator for the picker.
"""

import logging
import os
import re
import time
from pathlib import Path

import lameenc
import numpy as np
from kokoro_onnx import Kokoro

from . import store

MODEL_DIR = Path(os.environ.get("KOKORO_DIR", "/models"))
RATE = 24000
PAUSE = np.zeros(int(RATE * 0.4), dtype=np.float32)  # between paragraphs
BITRATE = 48  # kbps mono; plenty for speech
BYTES_PER_SECOND = BITRATE * 1000 // 8

log = logging.getLogger("tts")


class Preempted(Exception):
    pass


def _priority() -> tuple[str | None, int]:
    p = store.read_json(store.PRIORITY) or {}
    return p.get("book"), p.get("chapter", 0)


def _wanted_elsewhere(book_id: str, n: int) -> bool:
    """True when someone is waiting to listen to a different chapter that has no audio yet."""
    pri_book, pri_chapter = _priority()
    if (pri_book, pri_chapter) == (book_id, n):
        return False
    pri = store.load_book(pri_book or "")
    return bool(pri) and store.narration_requested(pri_book) and pri_chapter < len(pri["chapters"]) and pri_chapter not in store.audio_done(pri_book)


def next_job() -> tuple[dict, int] | None:
    pri_book, pri_chapter = _priority()
    books = [b for b in store.list_books() if store.narration_requested(b["id"])]
    books.sort(key=lambda b: b["id"] != pri_book)
    for book in books:
        done = store.audio_done(book["id"])
        first = store.narrate_from(book["id"])
        start = pri_chapter if book["id"] == pri_book else first
        count = len(book["chapters"])
        # Chapters before the book's start are skipped, unless someone pressed listen on one.
        for n in [*range(start, count), *range(first, min(start, count))]:
            if n not in done:
                return book, n
    return None


def _pieces(text: str, limit: int = 400) -> list[str]:
    """Runs of whole sentences, so a stop or delete doesn't wait out a long paragraph."""
    pieces, cur = [], ""
    for sentence in re.split(r"(?<=[.!?…])\s+", text):
        if cur and len(cur) + len(sentence) + 1 > limit:
            pieces.append(cur)
            cur = sentence
        else:
            cur = f"{cur} {sentence}" if cur else sentence
    return [*pieces, cur] if cur else pieces


def _encoder() -> lameenc.Encoder:
    enc = lameenc.Encoder()
    enc.set_bit_rate(BITRATE)
    enc.set_in_sample_rate(RATE)
    enc.set_channels(1)
    enc.set_quality(2)
    return enc


def make_samples(kokoro: Kokoro) -> None:
    """A few seconds of each narrator reading the same lines, for choosing one. Made once; a change
    to the sample text gives the files new names."""
    store.SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    for v in store.VOICES:
        path = store.sample_path(v["id"])
        if path.exists():
            continue
        try:
            audio = kokoro.create(store.SAMPLE_TEXT, voice=v["id"], speed=1.0, lang=store.voice_lang(v["id"]))[0]
        except Exception:
            log.exception("Couldn't make a sample of %s", v["id"])
            continue
        enc = _encoder()
        data = enc.encode((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()) + enc.flush()
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        log.info("Made a sample of %s", v["id"])
    for old in store.SAMPLES_DIR.glob("*.mp3"):
        if not old.name.endswith(f"-{store.SAMPLE_KEY}.mp3"):
            old.unlink(missing_ok=True)


def generate(kokoro: Kokoro, book: dict, n: int) -> None:
    folder = store.BOOKS_DIR / book["id"]
    texts = store.read_json(folder / "chapters" / f"{n}.json", [])
    timing = folder / "audio" / f"{n}.json"
    voice = store.voice(book["id"])
    if not texts:
        store.write_json(timing, {"starts": [], "duration": 0, "voice": voice})
        return

    # The MP3 grows paragraph by paragraph, and the .partial.json beside it records what's been
    # written, so the reader can start listening right away and paused work resumes where it left off.
    mp3 = folder / "audio" / f"{n}.mp3"
    tmp, partial = store.partial_paths(folder, n)
    state = store.read_json(partial) if tmp.exists() else None
    if state and state.get("voice", store.DEFAULT_VOICE) != voice:
        state = None  # begun in another narrator's voice: start again
    if state:
        with tmp.open("r+b") as f:
            f.truncate(state["bytes"])  # drop anything written after the last checkpoint
        starts, written = state["starts"], state["bytes"]
    else:
        tmp.write_bytes(b"")
        starts, written = [], 0
    # Constant bitrate, so the file length is the audio length.
    samples = written * RATE // BYTES_PER_SECOND
    enc = _encoder()
    began, began_at, last_status = len(starts), time.time(), 0.0

    def checkpoint() -> None:
        store.write_json(partial, {
            "starts": starts, "duration": round(written / BYTES_PER_SECOND, 3), "bytes": written, "segments": len(texts),
            "voice": voice,
        })

    def updated() -> bool:
        """The book was updated with new chapters since this started."""
        return (store.read_json(folder / "book.json") or {}).get("rev", 0) != book.get("rev", 0)

    def rewritten() -> bool:
        """An update changed this section's text, so what's narrated of it is thrown away."""
        if not updated() or store.read_json(folder / "chapters" / f"{n}.json") == texts:
            return False
        tmp.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
        return True

    def revoiced() -> bool:
        """Another narrator was chosen, so what's narrated in this one is thrown away."""
        if store.voice(book["id"]) == voice:
            return False
        tmp.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
        return True

    with tmp.open("ab") as out:
        def check() -> None:
            """Stop for a deleted or updated book, or pause (keeping what's written) when narration
            was turned off or someone is waiting on another chapter."""
            nonlocal written
            if not folder.exists() or rewritten() or revoiced():
                raise Preempted
            if updated() or not store.narration_requested(book["id"]) or _wanted_elsewhere(book["id"], n):
                tail = enc.flush()
                out.write(tail)
                written += len(tail)
                checkpoint()
                raise Preempted

        for i in range(len(starts), len(texts)):
            check()
            if time.time() - last_status > 2:
                done = i - began
                store.write_json(store.WORKER, {
                    "book": book["id"], "chapter": n, "segment": i, "segments": len(texts), "updated": time.time(),
                    "seconds_per_segment": (time.time() - began_at) / done if done else None,
                })
                last_status = time.time()

            parts = []
            try:
                for piece in _pieces(texts[i]):
                    check()
                    parts.append(kokoro.create(piece, voice=voice, speed=1.0, lang=store.voice_lang(voice))[0])
                audio = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
            except Preempted:
                raise
            except Exception:
                log.exception("Couldn't narrate segment %d of %s chapter %d", i, book["id"], n)
                audio = np.zeros(0, dtype=np.float32)
            starts.append(round(samples / RATE, 3))
            chunk = np.concatenate([audio.astype(np.float32), PAUSE])
            data = enc.encode((np.clip(chunk, -1, 1) * 32767).astype("<i2").tobytes())
            out.write(data)
            out.flush()
            written += len(data)
            samples += len(chunk)
            checkpoint()
        out.write(enc.flush())
    if rewritten() or revoiced():
        raise Preempted
    os.replace(tmp, mp3)
    store.write_json(timing, {"starts": starts, "duration": round(mp3.stat().st_size / BYTES_PER_SECOND, 3), "voice": voice})
    partial.unlink(missing_ok=True)
    if store.voice(book["id"]) != voice:  # changed in the moment it took to finish
        timing.unlink(missing_ok=True)
        mp3.unlink(missing_ok=True)
        raise Preempted


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("phonemizer").setLevel(logging.ERROR)  # warns on nearly every paragraph
    os.nice(10)  # keep the website responsive while narrating
    kokoro = Kokoro(str(MODEL_DIR / "kokoro-v1.0.onnx"), str(MODEL_DIR / "voices-v1.0.bin"))
    make_samples(kokoro)
    log.info("Ready; default narrator %s", store.DEFAULT_VOICE)
    while True:
        job = next_job()
        if not job:
            store.WORKER.unlink(missing_ok=True)
            time.sleep(5)
            continue
        book, n = job
        started = time.time()
        try:
            generate(kokoro, book, n)
            log.info("%s chapter %d/%d done in %.0fs", book["title"], n + 1, len(book["chapters"]), time.time() - started)
        except Preempted:
            log.info("%s chapter %d paused", book["title"], n + 1)
        except Exception:
            log.exception("Failed on %s chapter %d", book["id"], n)
            time.sleep(30)


if __name__ == "__main__":
    main()
