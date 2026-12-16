"""Punchline's prompts: one per line, blank lines and `#` comments skipped. `prompts.txt` is the
clean list; `prompts-spicy.txt` is for adults, used only when the host picks it in the lobby.
`{name}` in a prompt is filled in with a player who isn't answering it."""

from pathlib import Path


def read(name):
    text = (Path(__file__).parent / name).read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


PROMPTS = read("prompts.txt")
SPICY = read("prompts-spicy.txt")
