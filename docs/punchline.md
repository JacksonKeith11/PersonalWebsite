# Punchline (the game at /games/punchline)

Read this before changing anything in `app/punchline/`, `app/static/games/punchline/`, or the
`tools/punchline-*` scripts.

## What it is

A prompt-and-vote party game for 3-8 friends in the same room, each on their phone, in the vein of
the Jackbox prompt games. Someone makes a room (on a phone, or on a laptop plugged into the TV) and
the others join by its four-letter code.

Each of the first two rounds, every player gets two prompts and writes an answer to each; every
prompt goes to two players. Then the prompts come up one at a time with both answers and no names,
and everyone who didn't write them votes. The result names the authors and the voters. A vote is
worth 100 points times the round; all the votes (at least two) for one answer is a clean sweep,
worth another 100 times the round. The final (round three) is one prompt for everyone, and each
player votes for a favourite that isn't their own (300 a vote). Then the final scores, and the host
can take everyone back to the lobby.

## How it works

- `app/punchline/game.py`: `Room` is one table. Phases: `lobby`, `answer`, `vote`, `scores`
  (between rounds), `over`. `order` is who's playing. Each round is a list of matchups,
  `{prompt, by, answers, show, votes, gain, sweep}`: `by` the authors, `answers` pid -> text,
  `show` the order the answers are shown in (shuffled; votes arrive as an index into it, so the
  browser never learns who wrote what before the result), `votes` voter -> author.
- Pairing (`next_round`): the players are shuffled into a ring and prompt `i` goes to ring
  neighbours `i` and `i + 1`, so with 3+ players everyone answers two prompts against two different
  people.
- There's no tick loop, only one `loop.call_later` at a time (`Room.at`): the answer clock, the
  vote clock, and `REVEAL` seconds on a result before the next prompt. With the timer off there are
  no clocks at all and the host presses Next.
- The whole state goes to everyone after every change (`send_state`); each person's copy carries
  their own prompts (`mine`) while answering, and the matchup being voted on as they may see it
  (`m`, from `matchup_view`). There are no other messages besides `welcome`.
- From the browser: `timer`, `start`, `hurry` (end the answering, or stop the vote), `next` (the
  next prompt after a result, or the next round), `again` (all host only), `answer` (`i`, `text`)
  and `vote` (`cur`, `a`: a vote for an earlier prompt is dropped).
- **The TV** is a connection with `screen: true` in its hello (the page's `?tv`, or "Use this screen
  as the TV" on the menu, which makes the room from the TV). It's named "TV", never plays, votes or
  hosts, and the page gets `body.tv`, which shows the same screens in big type (sizes in `vw`) and
  hides the phone-only bits. When the TV makes the room, the first phone to join is the host.
- **The audience**: anyone who joins once a game has started watches, and gets a vote on every
  prompt like a player who isn't in it. They leave the room for good when they disconnect.
- `app/punchline/prompts.txt` is the clean prompt list, one per line, with `#` comments;
  `prompts-spicy.txt` is the adult one. The host picks `mix` in the lobby: `mixed` (both lists, the
  default, at the owner's request), `clean` or `spicy` (only the adult one). `{name}` is filled in with a player who
  isn't answering that prompt (`pick_prompt`). A room doesn't repeat a prompt until it has used
  the whole pool. A game uses `2 x players + 1`.
- The prompts are written for this game. Jackbox's own prompts (which fan sites list in full) stay
  out: write new ones in the same spirit instead.
- The page uses `games/shared/lobby.js` for its menu and lobby, with its `extra` (the `screen` flag)
  and `auto: false` (a TV link joins as the TV, not as the name saved in the browser).

## Design directives

- **Phones first, TV optional.** Everything needed to play is on the phone; the TV only shows. One
  prompt at a time to answer, big tap targets to vote, no keyboard shortcuts or hovers.
- **Nobody can stall the game.** Answering ends when everyone connected has answered, when the
  clock runs out (browsers send what's in the box; a prompt with one answer wins by default with
  100 times the round, one with none is skipped), or when the host moves on without them. A vote
  ends when everyone allowed to vote has, or on the clock, or when the host stops it.
- **Spicy by default, clean on request.** The owner wants the adult prompts in by default, so the
  page and the games list say some prompts are for adults, and the host can switch a room to clean
  only. The spicy list's header has its house rules (no kids, nothing hateful, nothing
  non-consensual).
- **Anonymous until the result.** Answers carry no author before the result, and the vote is by
  position in `show`, not by player.
- **Someone who drops comes back to the same seat** (the token in `localStorage`), with their
  prompts and answers.

## Gotchas

- **The TV and a player in the same browser share a token**, so `join` matches a returning
  connection on token *and* `screen`.
- `lobby.js` rewrites the address on `welcome` without `&tv`; `main.js` puts it back so a reloaded
  TV comes back as the TV.
- **Client-side keys**: the answer form and the vote cards are only rebuilt when their key
  (`round:i`, `round:cur:shown:voted:can`) changes, so typing and the fade-in aren't redone on
  every state. The keys restart each game, so they're cleared in the lobby.
- **A game with everyone disconnected waits**: the clock running out does nothing until someone is
  back; then the host can press on.
- The games live in the web process's memory: a deploy ends every game in progress.

## Checking a change

- `python3 tools/punchline-check.py` (under a second): games of 3-8 pretend players with a TV,
  checking the pairings, who may vote, anonymity and the points, plus bad answers, a timeout, a
  rejoin, the audience, `{name}` prompts and running out of prompts. In `tools/check-all.sh`.
- `node tools/punchline-smoke.js --serve` (about 20 s): a TV-sized browser makes the room, three
  players (two phone-sized) join and play a whole game, one reloading mid-round. In
  `tools/check-all.sh`; skipped where Playwright isn't installed. Add `--shots <folder>` for a
  screenshot of every screen.
- After changing its CSS or JS: `python3 tools/bump-version.py app/static/games/punchline`.
