"""Punchline's prompts, read from prompts.txt: one per line, blank lines and `#` comments skipped.
`{name}` in a prompt is filled in with a player who isn't answering it."""

from pathlib import Path

PROMPTS = [line.strip() for line in (Path(__file__).parent / "prompts.txt").read_text(encoding="utf-8").splitlines()
           if line.strip() and not line.lstrip().startswith("#")]
