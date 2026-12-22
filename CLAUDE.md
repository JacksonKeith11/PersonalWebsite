# jacksonfkeith.com

Personal site served from a MacBook: FastAPI in Docker (OrbStack), exposed through a Cloudflare Tunnel.

## Deploying

Pushing to `main` deploys. A job on the Mac polls GitHub every 2 minutes, fast-forwards, runs
`docker compose up -d --build web tts`, and rolls back if `http://localhost:8080/healthz` fails.
So commit and push straight to `main`; no branches or pull requests. The owner has said to do this by
default, without asking each time, here and in the Webnovel-translator repo. Check a change works before
pushing, since every push goes live.

Changes that need someone at the Mac (say so in the commit message and to the user):
- new or changed settings in `.env` (it holds every secret and is not in the repo; add new keys,
  empty, to `.env.example`)
- changes to the tunnel, OrbStack, or anything outside this repo

## Layout

- `app/main.py`: routes, serials login (`/login`), mounts `/static`; `app/auth.py`: the serials password gate
- `app/static/`: public pages (`/`, `/resume`, `/projects`, `/recipes`, `/games`) and assets
- `app/serials/`: unlisted serial-updates page (Gmail IMAP for Royal Road, AO3, fiction.live;
  XenForo "What's New" threadmarks for SpaceBattles, Sufficient Velocity, Questionable Questing)
- `app/books/` and `app/static/books/`: EPUB library, reader, story importer and Kokoro narration
  at `/books`, behind a username
- `app/translator/` and `app/static/books/translate.*`: the Chinese-to-English book translator at
  `/books/translate` (username and serials password), a worker in its own container that runs
  Claude Code on the owner's Claude plan and publishes the English book into the library as it
  grows; `app/translator/lotmtl/` is a copy of the Webnovel-translator repo's package
- `app/static/games/threefold/`: Roguelike Tactics (formerly Threefold Path, hence the folder names), a Phaser tactics
  roguelike at `/games/roguelike-tactics`
- `app/arena/` and `app/static/games/arena/`: Frag Arena, a multiplayer Quake-style shooter (three.js client,
  FastAPI WebSocket server with bots) at `/games/frag-arena`
- `app/brawl/` and `app/static/games/brawl/`: Board Brawl, a Mario Party-style board game for 2-4 friends (rooms by
  code, a FastAPI WebSocket server with bots, thirty-nine minigames, two of them 3D) at `/games/board-brawl`
- `app/static/games/song-guesser/`: Song Guesser, a name-that-tune game with synthesized arrangements at
  `/games/song-guesser`
- `app/saltbound/` and `app/static/games/saltbound/`: Saltbound, a 1-3 player co-op strategy RPG (hex overworld,
  dice combat, a rising sea as the clock; FastAPI WebSocket server, Phaser map) at `/games/saltbound`
- `app/kingfall/` and `app/static/games/kingfall/`: Kingfall, a 2D co-op boss rush for 1-4 players (online and couch,
  keyboard/mouse and controllers; twelve bosses, twelve weapons, twenty skills on cooldowns, upgrades between fights) at `/games/kingfall`
- `app/relay/` and `app/static/games/relay/`: Sketch Relay, a drawing-and-guessing party game for 3-8 friends (write,
  draw what you're handed, guess the drawing, pass it on; rooms by code, a FastAPI WebSocket server) at `/games/sketch-relay`
- `app/scramble/` and `app/static/games/scramble/`: Scramble, an obstacle-course race for 1-8 players with bots (a new
  course every round from seventy-five kinds of segment, items to hit each other with or leave on the course; each browser runs its own physics, a FastAPI WebSocket server relays, decides items and scores) at `/games/scramble`
- `app/holdfast/` and `app/static/games/holdfast/`: Holdfast, co-op tower defence for 1-4 players (one map, separate
  purses, thirty waves, fifteen towers with two crosspathable upgrade paths and a final evolution each, real projectiles, damage types and immunities, layered enemies, boss events, one-use items, a levelling hero each, eight maps (some with forks and gates that open later), endless mode, saves and records in `data/holdfast.db`; the fight runs on a FastAPI WebSocket server) at `/games/holdfast`
- `app/overlords/` and `app/static/games/overlords/`: Overlords, an auto-battler for 2-4 players with bots (a shop,
  bench and hex board each, units that merge into stars, sixteen traits; every fight is simulated on a FastAPI
  WebSocket server and played back in every browser, so anyone can watch any fight) at `/games/overlords`
- `app/punchline/` and `app/static/games/punchline/`: Punchline, a prompt-and-vote party game for 3-8 friends in the
  same room on their phones (two prompts each, head-to-head votes, a final for everyone; an optional TV screen; rooms
  by code, a FastAPI WebSocket server; the prompts are `app/punchline/prompts.txt`, and the opt-in adult ones `prompts-spicy.txt`) at `/games/punchline`
- `app/gamerelay/`: a packet relay at `/netrelay/ws` for Darkbloodsouls Ring, a Godot game in its own repo, so its
  online co-op needs no port forwarding (rooms by code, a star from the host to its clients; no page)
- `app/rooms.py` and `app/static/games/shared/net.js`: what the nine multiplayer games share (the WebSocket loop,
  sending, room codes; the browser's identity and reconnecting socket); `games/shared/lobby.js` and `lobby.css`:
  the menu and lobby Scramble, Holdfast, Overlords and Punchline share
- `tools/`: dev scripts (the tactics game's headless autoplay test, `threefold-art/`, the Python that draws its
  sprites, `song-guesser-check.js`, which checks Song Guesser's arrangements, and `song-guesser-midi/`, which
  turns MIDI transcriptions into Song Guesser choruses, `arena-*`, Frag Arena's checks, `brawl-*`, Board Brawl's, and `saltbound-*` plus `saltbound-art/`, Saltbound's; `kingfall-*` plus `kingfall-art/`, Kingfall's; `relay-*`, Sketch Relay's; `scramble-*`, Scramble's; `holdfast-*`, Holdfast's; `overlords-*` plus `overlords-art/`, Overlords'; `punchline-*`, Punchline's; `gamerelay-check.py`, the game relay's; `translator-check.py` and `sync-translator.sh`, the translator's; `check-all.sh`, every fast check, and
  `bump-version.py`, the cache versions)
- `data/`: runtime data (SQLite, books, audio); gitignored

## Area docs

Each area has a doc covering what it does, its design directives, and its gotchas. Don't read them
up front. Read the matching one before you change something in that area:

| Changing... | Read |
|---|---|
| `app/main.py`, `app/auth.py`, `app/rooms.py`, `games/shared/` (`net.js`, `lobby.js`, `lobby.css`), public pages, `style.css`, the nav bar, Dockerfiles, compose, deploy, `tools/check-all.sh`, `tools/bump-version.py` | `docs/site.md` |
| `app/serials/` | `docs/serials.md` |
| `app/books/`, `app/static/books/`, `tools/books-*` | `docs/books.md` |
| `app/translator/`, `app/static/books/translate.*`, `app/static/books/taste.js`, `Dockerfile.translator`, `tools/translator-check.py`, `tools/sync-translator.sh` | `docs/translator.md` |
| `app/static/games/threefold/`, `tools/threefold-autoplay.js`, `tools/threefold-art/` | `docs/game.md` |
| `app/static/games/song-guesser/`, `tools/song-guesser-check.js`, `tools/song-guesser-midi/` | `docs/song-guesser.md` |
| `app/arena/`, `app/static/games/arena/`, `tools/arena-*` | `docs/arena.md` |
| `app/brawl/`, `app/static/games/brawl/`, `tools/brawl-*` | `docs/brawl.md` |
| `app/saltbound/`, `app/static/games/saltbound/`, `tools/saltbound-*`, `tools/saltbound-art/` | `docs/saltbound.md` |
| Saltbound skills, classes, dice or balance | `docs/saltbound-skills.md` too |
| `app/kingfall/`, `app/static/games/kingfall/`, `tools/kingfall-*`, `tools/kingfall-art/` | `docs/kingfall.md` |
| `app/relay/`, `app/static/games/relay/`, `tools/relay-*` | `docs/relay.md` |
| `app/punchline/`, `app/static/games/punchline/`, `tools/punchline-*` | `docs/punchline.md` |
| `app/gamerelay/`, `tools/gamerelay-check.py` (the Godot game's relay; not Sketch Relay) | `docs/gamerelay.md` |
| `app/scramble/`, `app/static/games/scramble/`, `tools/scramble-*` | `docs/scramble.md` |
| `app/holdfast/`, `app/static/games/holdfast/`, `tools/holdfast-*` | `docs/holdfast.md` |
| `app/overlords/`, `app/static/games/overlords/`, `tools/overlords-*`, `tools/overlords-art/` | `docs/overlords.md` |
| Game sprites (`tools/threefold-art/`, `js/sprites.js`) | `docs/game-art.md` too |

When a change alters how an area works or turns up a new gotcha, update its doc in the same commit.

## Rules

- When you finish a task, send the owner a push notification (the automatic one doesn't reach them):
  one line saying what's done or what needs their answer.
- Never commit secrets, `.env`, or anything under `data/`.
- Keep requests to Royal Road, AO3, fiction.live and the forums to a minimum: use notification
  emails for serial updates where a site sends them, fetch only what a reader asked for, and space
  requests out (the books importer waits a second between them).
- Private pages stay noindex and `no-store`; serials stay behind `auth`, books behind a username.
- Cloudflare caches static files: when changing CSS/JS, bump its `?v=` with
  `python3 tools/bump-version.py <folder or file>` (a game's folder, `app/static/books`, or
  `app/static/style.css`); it updates every link together.
- Before pushing, run the checks for what you changed, not the rest: `tools/check-all.sh translator` (or
  `kingfall`, `sketch-relay`..., several at once) runs the general checks and those areas', in seconds for
  most. Run it with no names (everything, about seven and a half minutes) only when a change touches code
  the areas share: `app/main.py`, `app/auth.py`, `app/rooms.py`, `games/shared/`, or `requirements.txt`.
- Don't run long scripts (the Saltbound simulator, browser audits) when existing numbers answer the
  question. For a question, answer first from what's known (the area doc's latest numbers, earlier
  output, `python3 tools/saltbound-sim.py --last`), say how old it is, and offer a fresh run. When a
  run is needed, use the smallest that settles it (about two minutes), say how long before starting,
  run it in the background, and never queue several big batches at once.
- When building many changes in one batch, run the big balance test once, at the end. While
  iterating, use small spot tests only (`tools/check-all.sh saltbound`, `python3 tools/saltbound-sim.py 40
  normal --fast`, about 15 s, whose tally shows what happened, or a scratch script on two or three
  seeds). Full-bot batches are only for changes that directly affect game balance. If the end result needs a tuning pass, change
  everything you mean to change first, then test once; don't run a big batch per adjustment.
- Test the reader against public-domain EPUBs (e.g. Project Gutenberg), not the owner's books.
