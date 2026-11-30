"""A packet relay for games that do their own networking: Darkbloodsouls Ring, a Godot game whose
online co-op would otherwise need the host to forward a port. Everyone connects out to here instead.

One room per session, by four-letter code: the host opens it, up to three others join with the code.
The relay doesn't look inside the game's packets. It's a star, the shape Godot's multiplayer already
has with a server: what a client sends goes to the host, and what the host sends goes to one client
or to all of them (the host relays between clients itself).

Over the WebSocket:
  - The first message is JSON text: {"op": "host", "game": ..., "v": 1} or {"op": "join", "game": ...,
    "code": "ABCD", "v": 1}. The reply is {"op": "hosted", "code": ..., "id": 1},
    {"op": "joined", "id": n}, or {"op": "error", "msg": ...} and a hang-up.
  - Then binary frames. A client's frame is the game's packet, for the host. The host's frame starts
    with a little-endian int32 target (a client's id; 0 for every client; -id for every client but
    that one), and the client gets the rest. The host gets each client's packet with the sender's id
    in front, the same way.
  - Text from the relay to the host: {"op": "peer", "id": n} when a client joins and
    {"op": "left", "id": n} when one goes. The host may send {"op": "kick", "id": n}. When the host
    goes, every client gets {"op": "closed"} and the room is gone.
"""

import asyncio
import json
import logging
import secrets
import time

from fastapi import WebSocket, WebSocketDisconnect

from ..rooms import Codes, Refused, clean, dumps

log = logging.getLogger("gamerelay")

PROTOCOL = 1
# Games allowed to use the relay, and how many may be in a room (the host included).
GAMES = {"darkbloodsouls": 4}
MAX_PACKET = 64 * 1024
# Per connection: at most this many frames a second on average, in bursts of up to BURST.
RATE = 600
BURST = 1200
QUEUE = 1024

ROOMS = Codes(keep=0)


class Conn:
    def __init__(self, peer_id, queue):
        self.id = peer_id
        self.queue = queue
        self.tokens = BURST
        self.last = time.monotonic()

    def allow(self):
        """Token bucket: False when this connection is sending faster than RATE."""
        now = time.monotonic()
        self.tokens = min(BURST, self.tokens + (now - self.last) * RATE)
        self.last = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True


def send(conn, data):
    """Queue text (dict) or a binary frame (bytes) for one connection; hang it up if it's too far behind."""
    try:
        conn.queue.put_nowait(dumps(data) if isinstance(data, dict) else data)
    except asyncio.QueueFull:
        log.info("gamerelay: hanging up peer %s, send queue full", conn.id)
        while not conn.queue.empty():
            conn.queue.get_nowait()
        conn.queue.put_nowait(None)


class Room:
    def __init__(self, code, game, host_queue):
        self.code = code
        self.game = game
        self.empty_since = None
        self.host = Conn(1, host_queue)
        self.clients = {}

    def join(self, queue):
        if 1 + len(self.clients) >= GAMES[self.game]:
            raise Refused({"op": "error", "msg": "That room is full."})
        while True:
            peer_id = 2 + secrets.randbelow(2**31 - 3)
            if peer_id not in self.clients:
                break
        conn = Conn(peer_id, queue)
        self.clients[peer_id] = conn
        send(self.host, {"op": "peer", "id": peer_id})
        return conn

    def frame(self, conn, data):
        """A binary frame from one of the room's connections."""
        if conn is self.host:
            if len(data) < 4:
                return
            target = int.from_bytes(data[:4], "little", signed=True)
            payload = data[4:]
            if target > 0:
                if target in self.clients:
                    send(self.clients[target], payload)
            else:
                for peer_id, client in list(self.clients.items()):
                    if peer_id != -target:
                        send(client, payload)
        else:
            send(self.host, conn.id.to_bytes(4, "little", signed=True) + data)

    def text(self, conn, msg):
        """A JSON message after the hello: the host can kick a client."""
        if conn is self.host and msg.get("op") == "kick":
            client = self.clients.get(msg.get("id"))
            if client:
                send(client, {"op": "closed"})
                client.queue.put_nowait(None)

    def leave(self, conn):
        if conn is self.host:
            for client in self.clients.values():
                send(client, {"op": "closed"})
                client.queue.put_nowait(None)
            self.clients.clear()
            ROOMS.rooms.pop(self.code, None)
        elif self.clients.pop(conn.id, None) is not None:
            send(self.host, {"op": "left", "id": conn.id})


def enter(hello, queue):
    """The first message: open a room, or join one. Returns (room, connection)."""
    if hello.get("v") != PROTOCOL:
        raise Refused({"op": "error", "msg": "This version of the game is too old for the relay: update it."})
    game = clean(hello.get("game"), 32)
    if game not in GAMES:
        raise Refused({"op": "error", "msg": "Unknown game."})
    if hello.get("op") == "host":
        room = ROOMS.new(lambda code: Room(code, game, queue))
        send(room.host, {"op": "hosted", "code": room.code, "id": 1})
        return room, room.host
    if hello.get("op") == "join":
        room = ROOMS.find(hello.get("code"))
        if room is None or room.game != game:
            raise Refused({"op": "error", "msg": "There's no room with that code."})
        conn = room.join(queue)
        send(conn, {"op": "joined", "id": conn.id})
        return room, conn
    raise Refused({"op": "error", "msg": "Say host or join first."})


async def _writer(ws: WebSocket, queue: asyncio.Queue):
    while True:
        data = await queue.get()
        if data is None:
            await ws.close()
            return
        if isinstance(data, bytes):
            await ws.send_bytes(data)
        else:
            await ws.send_text(data)


async def serve(ws: WebSocket):
    """Run one relay connection until it closes."""
    await ws.accept()
    queue = asyncio.Queue(maxsize=QUEUE)
    room = conn = writer = None
    try:
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
        if not isinstance(hello, dict):
            return
        try:
            room, conn = enter(hello, queue)
        except Refused as e:
            await ws.send_text(dumps(e.msg))
            await ws.close()
            return
        writer = asyncio.create_task(_writer(ws, queue))
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if data is not None:
                if len(data) <= MAX_PACKET and conn.allow():
                    room.frame(conn, data)
            elif msg.get("text"):
                try:
                    parsed = json.loads(msg["text"])
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    room.text(conn, parsed)
    except (WebSocketDisconnect, TimeoutError, ValueError, RuntimeError):
        pass
    finally:
        if conn is not None:
            room.leave(conn)
        if writer is not None:
            writer.cancel()
