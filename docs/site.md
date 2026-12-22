# Site core, public pages and deploy

Read this before changing `app/main.py`, `app/auth.py`, the public pages in `app/static/`
(`index.html`, `resume.html`, `projects.html`, `recipes.html`, `games.html`, `style.css`), the
Dockerfiles, `docker-compose.yml`, or anything about how the site is served.

## What's here

- `app/main.py` is the FastAPI app. Each public page is a plain `FileResponse` of a static HTML
  file. `/static` is mounted from `app/static/`. `/healthz` returns `{"status": "ok"}`.
- The lifespan hook starts two background threads: the serials scheduler (only when `SERIALS_PATH`
  is set) and `books.epub.refresh_all`, which rebuilds books stored in an older format.
- `app/auth.py` is the shared-password gate for the serials page: `SERIALS_PASSWORD`, an HMAC cookie
  `serials_auth`, and `PRIVATE_HEADERS` (`noindex`, `no-store`) for every private response.
  `POST /login` belongs to the serials page. The books library has its own `/books/login`
  (a username, no password; see `docs/books.md`).
- `app/arena/routes.py` adds Frag Arena's page and WebSocket (`docs/arena.md`),
  `app/brawl/routes.py` Board Brawl's (`docs/brawl.md`) and `app/saltbound/routes.py` Saltbound's
  (`docs/saltbound.md`), and `app/kingfall/routes.py` Kingfall's (`docs/kingfall.md`) `app/relay/routes.py` Sketch Relay's (`docs/relay.md`), `app/scramble/routes.py` Scramble's (`docs/scramble.md`), `app/holdfast/routes.py` Holdfast's (`docs/holdfast.md`) `app/overlords/routes.py` Overlords' (`docs/overlords.md`) and `app/punchline/routes.py` Punchline's (`docs/punchline.md`). Their games live in the web process's memory, so uvicorn must keep running
  a single worker. `app/gamerelay/routes.py` adds `/netrelay/ws`, the packet relay for Darkbloodsouls Ring
  (a Godot game; `docs/gamerelay.md`), whose rooms live in memory the same way.
- `app/rooms.py` is what the nine multiplayer games share on the server: the WebSocket loop
  (`serve(ws, enter)`: a first `hello`, then each message to `room.handle`, `room.leave` on close),
  sending to one connection through its own queue (`push`, hanging up a connection too far behind),
  `Refused` to turn a browser away with a message, rooms by four-letter code (`Codes`), `clean` for
  browser text and `page_version` for a page's `?v=` (the `?v=` of its module script, which is what the
  browser sends: a shared stylesheet linked earlier on the page can carry an older one). In the browser,
  `app/static/games/shared/net.js` is the shared half: `identity(key)` (the localStorage token and
  per-tab id) and `GameSocket` (connects, says hello, reconnects after 1, 2, 4… 16 s). Beside it,
  `lobby.js` and `lobby.css` are the menu and lobby of a room-code game (a name, make a room or join by
  code, the reload and error messages), used by Scramble, Holdfast, Overlords and Punchline (which adds `extra` hello fields and `auto: false`): a new room-code game should
  start from them rather than copy another game's menu. `lobby.js` reads the page's version from its
  one `<script type=module src>`, and bumping `games/shared` updates every game that links it.
- `data/` holds runtime state (`serials.db`, `books/`). It's mounted into both containers and is
  gitignored.

## Deploy

- Pushing to `main` deploys it. A job on the Mac polls GitHub every 2 minutes, fast-forwards, runs
  `docker compose up -d --build web tts`, and rolls back if `http://localhost:8080/healthz` fails.
  Anything that breaks app startup (an import error, a bad route) gets rolled back. Anything that
  starts but is broken goes live.
- Services in `docker-compose.yml`:
  - `web`: uvicorn on port 8000, published as 8080.
  - `tts`: the Kokoro narrator, built from `Dockerfile.tts`. It only gets `app/__init__.py` and
    `app/books`, so the worker may import only from there and the stdlib, numpy, lameenc and
    kokoro_onnx.
  - `translator`: the book translator's worker, built from `Dockerfile.translator` (Claude Code's
    native binary plus `app/__init__.py`, `app/books` and `app/translator`; see `docs/translator.md`).
    The deploy command doesn't name it: `web` `depends_on` it, which makes the deploy build and
    start it too. It gets one secret, `CLAUDE_CODE_OAUTH_TOKEN`, through `environment:`, not the
    whole `.env`.
  - `tunnel`: cloudflared, under the `tunnel` profile. The deploy job doesn't rebuild it.
- Both host jobs live outside the repo, in `~/.local/bin` with launchd agents in
  `~/Library/LaunchAgents` and logs in `~/Library/Logs`, so merged code can't change what runs on the
  host:
  - `personal-site-deploy.sh` (every 2 minutes) records the last commit that went live in
    `~/.local/state/personal-site-deploy/deployed` and deploys when `origin/main` differs from it, so
    a pull into the checkout doesn't hide a push. It clears a lock left by a run that died (a crash
    or a flat battery mid-build).
  - `personal-site-power.sh` (every minute) pauses `tts` while the Mac is on battery and unpauses it
    on the charger. Narration keeps every core busy and empties the battery in about 90 minutes.
    A deploy recreates `tts` running, and the next check pauses it again.
- Secrets live only in `.env` on the Mac. A new setting means: add it, empty, to `.env.example`, and
  tell the user it needs setting at the Mac.

## Design directives

- Public pages share a look: `style.css` gives the paper card on a tan background, with Source
  Serif 4 and Source Sans 3. New public pages copy an existing one (`recipes.html` is the
  simplest) and add a route in `main.py`.
- Private pages stay `noindex` and `no-store` (`auth.PRIVATE_HEADERS`). Serials stay behind the
  password; books stay behind a username.
- Keep the site light: no build step, no JS frameworks on the public pages.

## Gotchas

- **The resume lives in three places.** `tools/resume/resume.html` is the source of the PDF: edit it, then
  `node tools/resume/render.js` rewrites `app/static/Jackson-Keith-Resume.pdf` (check `pdfinfo` still says one
  page). `app/static/resume.html` is the web copy and is edited by hand to match.
- **The nav bar exists in six places:** `index.html`, `resume.html`, `projects.html`,
  `recipes.html`, `games.html`, and the `NAV` string in `app/books/pages.py`. Each copy marks its
  own page with `aria-current="page"`. Add or rename links in all of them.
- **The favicon** is `app/static/favicon.svg` (a cream serif "JK" on accent brown, letters as
  outlines so it doesn't need the font), `favicon.ico` (16/32/48, also served at `/favicon.ico` by
  `main.py` for pages without a link) and `apple-touch-icon.png` (180px, square corners: iOS rounds
  them). Every page links all three right after its viewport tag, including the games, `HEAD` in
  `app/books/pages.py` and both serials pages; a new page copies those three lines.
- **Cloudflare caches `/static`.** After changing `style.css`, run `python3 tools/bump-version.py
  app/static/style.css`: it bumps every link to it (the public pages, Song Guesser's `index.html`,
  `STYLE` in `app/books/pages.py`) and `ASSET_VERSION`, since the books service worker caches `STYLE`.
  `python3 tools/bump-version.py --check` lists any file linked with two different versions.
- **Before pushing**, `tools/check-all.sh <area>...` runs the general checks and the named areas' (about five seconds
  for `translator`); with no names it runs every fast check in the repo (about seven and a half minutes), for code the
  areas share. They are: the app imports, cache versions agree, every browser JS file parses (`tools/check-js.sh`), and each game's
  own checks. Browser smoke tests need a running server and live in each area's doc, except Kingfall's
  Sketch Relay's, Scramble's, Holdfast's, Overlords' and Punchline's (`tools/<game>-smoke.js --serve`), which start their own and are in `check-all.sh`; a check that exits
  77 is reported as `skip` (Playwright isn't installed), not a failure.
- **`node --check file.js` doesn't catch syntax errors in the games' ES modules**: here a `.js` file
  isn't parsed as a module, and broken code passes. `tools/check-js.sh` checks a `.mjs` copy of each.
- **The serials route is registered at import time.** It's only registered if `SERIALS_PATH` was
  set when the app started. Changing `.env` needs a restart.
- uvicorn runs with `--proxy-headers` because requests arrive through the tunnel. Cookies are set
  `secure=True`, so logging in over plain `http://localhost:8080` won't stick in a browser.
- `README.md` is the human-facing overview; keep its table of paths current when adding a page.
