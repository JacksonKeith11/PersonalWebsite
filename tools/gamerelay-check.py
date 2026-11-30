"""Checks the game relay (app/gamerelay) with pretend game clients over real WebSockets.

    python3 tools/gamerelay-check.py

A host opens a room, clients join by code, and packets go where they should: a client's to the host
with its id in front, the host's to one client, to all, or to all but one. Then the edges: a full room,
a wrong code, an unknown game, an old version, a kick, an oversized frame, a client leaving and the
host leaving.
"""

import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

GAME = "darkbloodsouls"
failures = 0


def check(ok, what):
    global failures
    print(("ok    " if ok else "FAIL  ") + what)
    if not ok:
        failures += 1


def hello(ws, **msg):
    ws.send_text(json.dumps({"game": GAME, "v": 1, **msg}))
    return json.loads(ws.receive_text())


def to(target, payload):
    return struct.pack("<i", target) + payload


def run(client):
    with client.websocket_connect("/netrelay/ws") as host:
        opened = hello(host, op="host")
        code = opened.get("code", "")
        check(opened.get("op") == "hosted" and opened.get("id") == 1 and len(code) == 4, "a host opens a room and gets a code")

        with client.websocket_connect("/netrelay/ws") as a, client.websocket_connect("/netrelay/ws") as b:
            ja = hello(a, op="join", code=code.lower())
            pa = json.loads(host.receive_text())
            jb = hello(b, op="join", code=code)
            pb = json.loads(host.receive_text())
            check(ja.get("op") == "joined" and ja.get("id", 0) > 1 and pa == {"op": "peer", "id": ja["id"]},
                  "a client joins by code (any case) and the host hears of it")
            ida, idb = ja["id"], jb["id"]
            check(ida != idb and pb.get("id") == idb, "each client gets its own id")

            a.send_bytes(b"from-a")
            got = host.receive_bytes()
            check(got == struct.pack("<i", ida) + b"from-a", "a client's packet reaches the host with the sender's id in front")

            host.send_bytes(to(idb, b"just-b"))
            check(b.receive_bytes() == b"just-b", "the host can send to one client")
            host.send_bytes(to(0, b"everyone"))
            check(a.receive_bytes() == b"everyone" and b.receive_bytes() == b"everyone", "and to every client")
            host.send_bytes(to(-ida, b"not-a"))
            check(b.receive_bytes() == b"not-a", "and to every client but one")
            host.send_bytes(to(ida, b"after"))
            check(a.receive_bytes() == b"after", "(the one left out got nothing in between)")

            host.send_bytes(to(ida, b"x" * (64 * 1024 + 10)))
            host.send_bytes(to(ida, b"small"))
            check(a.receive_bytes() == b"small", "an oversized frame is dropped")

            with client.websocket_connect("/netrelay/ws") as c:
                hello(c, op="join", code=code)
                json.loads(host.receive_text())
                with client.websocket_connect("/netrelay/ws") as d:
                    full = hello(d, op="join", code=code)
                    check(full.get("op") == "error" and "full" in full.get("msg", ""), "a fifth knight is turned away: the room is full")
                idc = json.loads(json.dumps({"id": 0}))  # placeholder so the linter keeps quiet
                del idc

            left = json.loads(host.receive_text())
            check(left.get("op") == "left", "the host hears when a client leaves")

            host.send_text(json.dumps({"op": "kick", "id": idb}))
            check(json.loads(b.receive_text()) == {"op": "closed"}, "the host can kick a client")

        with client.websocket_connect("/netrelay/ws") as w:
            check(hello(w, op="join", code="ZZZZ").get("op") == "error", "a wrong code is refused")
        with client.websocket_connect("/netrelay/ws") as w:
            w.send_text(json.dumps({"op": "host", "game": "other", "v": 1}))
            check(json.loads(w.receive_text()).get("op") == "error", "an unknown game is refused")
        with client.websocket_connect("/netrelay/ws") as w:
            w.send_text(json.dumps({"op": "host", "game": GAME, "v": 0}))
            check("update" in json.loads(w.receive_text()).get("msg", ""), "an old version is told to update")

        with client.websocket_connect("/netrelay/ws") as e:
            hello(e, op="join", code=code)
            json.loads(host.receive_text())
            host.close()
            check(json.loads(e.receive_text()) == {"op": "closed"}, "when the host leaves, its clients are told the room is closed")

    with client.websocket_connect("/netrelay/ws") as late:
        check(hello(late, op="join", code=code).get("op") == "error", "and the room is gone")


with TestClient(app) as test_client:  # one event loop for every connection, as under uvicorn
    run(test_client)

print("RESULT: %d failure(s)" % failures)
sys.exit(1 if failures else 0)
