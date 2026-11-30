"""The game relay's WebSocket (see relay.py)."""

from fastapi import APIRouter, WebSocket

from . import relay

router = APIRouter()


@router.websocket("/netrelay/ws")
async def socket(ws: WebSocket):
    await relay.serve(ws)
