# Game relay (for Darkbloodsouls Ring)

`app/gamerelay/relay.py` (rooms, routing, the WebSocket loop), `app/gamerelay/routes.py` (the route) and
`tools/gamerelay-check.py`. It serves the online co-op of Darkbloodsouls Ring, a Godot game in its own
repo (JacksonKeith11/Darkbloodsouls-Ring; its side is `scripts/relay_peer.gd` and `docs/online.md`). It
lets friends play without anyone forwarding a port: every player connects out to `/netrelay/ws`.
There's no page.

## How it works

- **Rooms:** a host opens a room and gets a four-letter code (`rooms.Codes`). Up to three others join
  with it (`GAMES` sets the limit per game, the host included). When the host leaves, every client gets
  `{"op": "closed"}` and the room is deleted at once.
- **The game's packets pass through unread.** It's a star, the shape Godot's multiplayer has with a
  server:
  - A client's binary frame goes to the host, with the sender's id (a little-endian int32) in front.
  - The host's frame starts with an int32 target: a client's id, 0 for every client, or `-id` for every
    client but one. The relay strips it.
  - Clients never reach each other directly; Godot relays between them through the host.
- **Text messages:**
  - The hello: `{"op": "host" | "join", "game", "v", "code"}`.
  - The replies: `hosted` with the code and id 1, `joined` with a random id, or `error` with a message.
  - Host notices: `peer` and `left`.
  - The host may send `kick`.
- **Limits:** frames over 64 KB are dropped, and so is anything beyond 600 frames a second per
  connection (a token bucket with bursts to 1200). A connection whose 1024-frame send queue fills is hung
  up. It's the same writer-task pattern as `app/rooms.py`, but sending bytes as well as text, which is
  why it has its own loop instead of `rooms.serve`.
- **The game's traffic:** a few kilobytes a second per player. Snapshots run at 30 Hz per knight and 20
  Hz for the boss, plus moves as they start.

## Directives

- **Keep it a dumb pipe.** All game logic lives in the game; the relay only routes.
- **The protocol has two halves:** `PROTOCOL` must match `RelayPeer.PROTOCOL` in the game. Bumping it
  makes older game builds see "update the game", so deploy the site before releasing a game build that
  needs it.
- **Allowed games:** only the games in `GAMES` may open rooms.

## Gotchas

- **One process:** rooms live in the web process's memory, like the browser games' rooms. A deploy
  drops every room, and the game ends that session ("The host ended the session").
- **Testing with Starlette's `TestClient`:** use it as a context manager (`with TestClient(app) as
  client`). Without one, each WebSocket runs on its own event loop and the connections' asyncio queues
  never wake each other, so the check hangs. `tools/gamerelay-check.py` does it that way.
- **End to end:** the game's own `tools/net-test.sh --relay` plays real Godot hosts and clients through a
  local copy. Run `python3 -m uvicorn app.main:app --port 8765` here, then
  `DBR_RELAY_URL=ws://127.0.0.1:8765/netrelay/ws tools/net-test.sh --relay` in the game's repo.
