"""Punchline's page and its WebSocket."""

from pathlib import Path

from fastapi import APIRouter, WebSocket
from fastapi.responses import FileResponse

from ..rooms import Refused, page_version, serve
from . import game

PAGE = Path(__file__).parent.parent / "static" / "games" / "punchline" / "index.html"
# A tab opened before a deploy runs the old game code against the new server, so it's told to reload.
VERSION = page_version(PAGE)

router = APIRouter()


@router.get("/games/punchline", include_in_schema=False)
def page():
    return FileResponse(PAGE)


def enter(hello, queue):
    if str(hello.get("v")) != VERSION:
        raise Refused({"t": "reload"} if hello.get("v") else
                      {"t": "error", "msg": "Punchline has just been updated: reload the page to play."})
    room = game.ROOMS.new(game.Room) if hello.get("create") else game.ROOMS.find(hello.get("room"))
    if room is None:
        raise Refused({"t": "error", "msg": "There's no room with that code."})
    return room, room.join(queue, hello.get("name"), hello.get("token"), hello.get("tab"), hello.get("screen") is True)


@router.websocket("/games/punchline/ws")
async def socket(ws: WebSocket):
    await serve(ws, enter)
