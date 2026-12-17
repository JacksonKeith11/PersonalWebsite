"""Punchline: a prompt-and-vote party game for 3-8 friends in the same room, each on their phone.

Every round, each player is handed two prompts ("The worst thing to say on a first date") and
writes a funny answer to each. Every prompt goes to exactly two players, so once the answers are
in, the prompts come up one at a time: the two answers are shown side by side without names, and
everyone else votes for the one they like better. Votes are points (worth more each round). After
two rounds comes the final: one prompt, everyone answers, everyone votes for a favourite that isn't
their own.

A laptop on the TV can join a room as a *screen*: it shows the room code, the prompts, the answers
and the scores in big type, and never plays or votes. Anyone who joins mid-game watches and votes
with the audience; their votes count like anyone else's.

The prompts mix the clean and the adult lists unless the host picks "clean" or "spicy" in the lobby (`mix`).

A room is one game table: `Room.handle` takes the browsers' messages, and the (small) state is sent
to everyone whenever it changes, each copy with that person's own prompts in it (`mine`).
"""

import asyncio
import random
import time

from ..rooms import Codes, Refused, clean, hang_up, push
from .prompts import PROMPTS, SPICY

MIN_PLAYERS = 3
MAX_PLAYERS = 8
COLORS = ["#d9482b", "#3f7fd9", "#d9a515", "#3fa55a", "#8a4fc9", "#d9558f", "#2aa5a5", "#8a6a3a"]
MAX_IN_ROOM = 24  # players, the audience and screens
ROOM_KEEP = 30 * 60  # how long a room with nobody connected lingers, for rejoining
ANSWER_LEN = 70
ROUNDS = 3  # the last one is the final: one prompt for everyone
POINTS = 100  # a vote is worth this times the round number
SWEEP = 100  # times the round: every vote (at least two) went one way

# Seconds for each part of a round, by the room's timer setting; "off" waits for everyone.
TIMES = {"normal": {"answer": 90, "final": 60, "vote": 20},
         "relaxed": {"answer": 180, "final": 120, "vote": 40}}
TIMERS = ("normal", "relaxed", "off")
MIXES = ("clean", "mixed", "spicy")  # which prompts: the clean list, both, or only the spicy one
GRACE = 2.5  # after the clock runs out, for browsers to send in what's in the box
REVEAL = 8  # seconds a result stays up before the next prompt (with a timer on)


class Player:
    def __init__(self, pid, name, color, queue, token, tab, screen):
        self.id = pid
        self.name = name
        self.color = color
        self.queue = queue
        self.token = token
        self.tab = tab
        self.screen = screen
        self.connected = True
        self.closing = False
        self.score = 0


class Room:
    def __init__(self, code):
        self.code = code
        self.players: dict[int, Player] = {}
        self.next_id = 1
        self.host = None
        self.timer = "normal"
        self.mix = "mixed"
        self.phase = "lobby"  # lobby, answer, vote, scores, over
        self.round = 0
        self.order = []  # the ids of who's playing
        self.matchups = []  # this round's prompts: {prompt, by, answers, show, votes, gain, sweep}
        self.cur = 0  # the matchup being voted on
        self.shown = False  # its result is showing
        self.gained = {}  # pid -> points this round
        self.used = set()  # prompts this room has already had
        self.deadline = None  # monotonic time the clock runs out, if there's a clock
        self.alarm = None
        self.empty_since = None

    # ------------------------------------------------------------ plumbing

    def send(self, p, data):
        if not p.connected or p.closing or p.queue is None:
            return
        if not push(p.queue, data, p.name, "punchline"):
            p.closing = True

    def at(self, delay, fn):
        """Call `fn` in `delay` seconds, instead of whatever was waiting (None: nothing)."""
        if self.alarm is not None:
            self.alarm.cancel()
        self.alarm = asyncio.get_running_loop().call_later(delay, fn) if fn else None

    def clock(self, part):
        """Start the clock for a part of the round ("answer", "final", "vote"), or none."""
        if self.timer == "off":
            self.deadline = None
            self.at(0, None)
        else:
            secs = TIMES[self.timer][part]
            self.deadline = time.monotonic() + secs
            self.at(secs + GRACE, self.times_up)

    def playing(self, p):
        return p.id in self.order

    def final(self):
        return self.round == ROUNDS

    def anyone_here(self):
        return any(p.connected and not p.screen for p in self.players.values())

    # ------------------------------------------------------------ joining and leaving

    def join(self, queue, name, token, tab, screen=False):
        token, tab = clean(token, 40), clean(tab, 40)
        name = "TV" if screen else clean(name, 16) or "Player"
        p = next((q for q in self.players.values() if token and q.token == token and q.screen == screen), None)
        if p is not None and p.connected and p.tab != tab:
            p, token = None, ""  # a second tab of the same browser: someone new
        if p is not None:
            if p.connected and p.queue is not None:
                hang_up(p.queue)
            p.queue, p.tab, p.connected, p.closing = queue, tab, True, False
            if p.name != name and not screen:
                p.name = self.unique_name(name, skip=p)
        else:
            if len(self.players) >= MAX_IN_ROOM:
                raise Refused({"t": "error", "msg": "That room is full."})
            used = {q.color for q in self.players.values() if not q.screen}
            color = "#6f6355" if screen else next((c for c in COLORS if c not in used), random.choice(COLORS))
            p = Player(self.next_id, name if screen else self.unique_name(name), color, queue, token or None, tab, screen)
            self.next_id += 1
            self.players[p.id] = p
        if not screen and (self.host not in self.players or not self.players[self.host].connected):
            self.host = p.id
        self.empty_since = None
        self.send(p, {"t": "welcome", "you": p.id, "code": self.code, "screen": screen,
                      "min": MIN_PLAYERS, "max": MAX_PLAYERS, "len": ANSWER_LEN, "rounds": ROUNDS})
        if self.phase == "answer":
            self.check_answers()  # they may be the only one here, with their answers already in
        self.send_state()
        return p

    def leave(self, p, queue):
        if p.queue is not queue or not p.connected:
            return
        p.connected = False
        p.queue = None
        if not self.playing(p):
            self.players.pop(p.id, None)
        if self.host == p.id:
            nxt = next((q for q in self.players.values() if q.connected and not q.screen), None)
            self.host = nxt.id if nxt else self.host
        if not any(q.connected for q in self.players.values()):
            self.empty_since = time.monotonic()
        if self.phase == "answer":
            self.check_answers()  # the round may have been waiting only on them
        elif self.phase == "vote":
            self.check_votes()
        self.send_state()

    def unique_name(self, name, skip=None):
        taken = {q.name for q in self.players.values() if q is not skip}
        if name not in taken:
            return name
        n = 2
        while f"{name[:13]} {n}" in taken:
            n += 1
        return f"{name[:13]} {n}"

    # ------------------------------------------------------------ messages

    def handle(self, p, msg):
        t = msg.get("t")
        host = p.id == self.host
        if t == "timer" and host and self.phase == "lobby" and msg.get("v") in TIMERS:
            self.timer = msg["v"]
        elif t == "mix" and host and self.phase == "lobby" and msg.get("v") in MIXES:
            self.mix = msg["v"]
        elif t == "start" and host and self.phase == "lobby":
            self.start()
        elif t == "answer" and self.phase == "answer":
            self.answer(p, msg.get("i"), msg.get("text"))
        elif t == "vote" and self.phase == "vote":
            self.vote(p, msg.get("cur"), msg.get("a"))
        elif t == "hurry" and host and self.phase == "answer":
            self.start_vote()
        elif t == "hurry" and host and self.phase == "vote" and not self.shown:
            self.reveal()
        elif t == "next" and host and self.phase == "vote" and self.shown:
            self.next_matchup()
        elif t == "next" and host and self.phase == "scores":
            self.next_round()
        elif t == "again" and host and self.phase == "over":
            self.to_lobby()
        else:
            return
        self.send_state()

    # ------------------------------------------------------------ a game

    def start(self):
        seats = [p.id for p in self.players.values() if p.connected and not p.screen][:MAX_PLAYERS]
        if len(seats) < MIN_PLAYERS:
            return
        self.order = seats
        for p in self.players.values():
            p.score = 0
        self.round = 0
        self.next_round()

    def pick_prompt(self, authors):
        """A prompt the room hasn't had yet, with any {name} filled in by someone not answering it."""
        pool = {"clean": PROMPTS, "mixed": PROMPTS + SPICY, "spicy": SPICY}[self.mix]
        fresh = [q for q in pool if q not in self.used]
        if not fresh:
            self.used.difference_update(pool)
            fresh = list(pool)
        prompt = random.choice(fresh)
        self.used.add(prompt)
        if "{name}" in prompt:
            others = [self.players[pid].name for pid in self.order if pid not in authors]
            pool = others or [self.players[pid].name for pid in self.order]
            prompt = prompt.replace("{name}", random.choice(pool))
        return prompt

    def next_round(self):
        self.round += 1
        self.gained = {}
        if self.final():
            groups = [list(self.order)]
        else:
            # Each prompt goes to two players next to each other in a shuffled ring, so everyone
            # answers two prompts and faces two different people.
            ring = random.sample(self.order, len(self.order))
            groups = [[ring[i], ring[(i + 1) % len(ring)]] for i in range(len(ring))]
        self.matchups = [{"prompt": self.pick_prompt(g), "by": g, "answers": {}, "show": [],
                          "votes": {}, "gain": {}, "sweep": None} for g in groups]
        self.phase = "answer"
        self.clock("final" if self.final() else "answer")
        self.check_answers()

    def mine(self, pid):
        return [i for i, m in enumerate(self.matchups) if pid in m["by"]]

    def finished(self, pid):
        return all(pid in self.matchups[i]["answers"] for i in self.mine(pid))

    def answer(self, p, i, text):
        if type(i) is not int or not 0 <= i < len(self.matchups):
            return
        m = self.matchups[i]
        text = clean(text, ANSWER_LEN)
        if p.id not in m["by"] or p.id in m["answers"] or not text:
            return
        m["answers"][p.id] = text
        self.check_answers()

    def check_answers(self):
        """Move on to the votes once everyone who's connected has answered all their prompts."""
        if self.phase == "answer" and all(self.finished(pid) or not self.players[pid].connected for pid in self.order):
            if self.anyone_here():
                self.start_vote()

    def times_up(self):
        # With everyone gone, wait for someone to come back rather than play the game out alone.
        if not self.anyone_here():
            return
        if self.phase == "answer":
            self.start_vote()
        elif self.phase == "vote" and not self.shown:
            self.reveal()
        elif self.phase == "vote":
            self.next_matchup()
        self.send_state()

    def start_vote(self):
        self.phase = "vote"
        self.cur = -1
        self.next_matchup()

    def next_matchup(self):
        """Put up the next prompt with answers to vote on; after the last, the scores."""
        self.cur += 1
        while self.cur < len(self.matchups) and not self.matchups[self.cur]["answers"]:
            self.cur += 1  # nobody answered it
        if self.cur >= len(self.matchups):
            self.phase = "over" if self.final() else "scores"
            self.deadline = None
            self.at(0, None)
            return
        m = self.matchups[self.cur]
        m["show"] = random.sample(list(m["answers"]), len(m["answers"]))
        self.shown = False
        if len(m["show"]) < 2:
            self.reveal()  # one answer: it wins by default
            return
        self.clock("vote")
        self.check_votes()

    def can_vote(self, p, m):
        """Whether `p` gets a vote on matchup `m`: not the TV, and not on their own head-to-head."""
        return p.connected and not p.screen and (self.final() or p.id not in m["by"])

    def vote(self, p, cur, a):
        if self.shown or cur != self.cur or type(a) is not int:
            return
        m = self.matchups[self.cur]
        if not self.can_vote(p, m) or p.id in m["votes"] or not 0 <= a < len(m["show"]):
            return
        if m["show"][a] == p.id:
            return  # your own answer, in the final
        m["votes"][p.id] = m["show"][a]
        self.check_votes()

    def check_votes(self):
        if self.phase != "vote" or self.shown:
            return
        m = self.matchups[self.cur]
        if all(q.id in m["votes"] for q in self.players.values() if self.can_vote(q, m)):
            self.reveal()

    def reveal(self):
        """Show who wrote what and who voted for it, and add up the points."""
        m = self.matchups[self.cur]
        self.shown = True
        worth = POINTS * self.round
        gain = {pid: 0 for pid in m["show"]}
        if len(m["show"]) == 1:
            gain[m["show"][0]] = worth  # the only answer
        for author in m["votes"].values():
            gain[author] += worth
        picked = set(m["votes"].values())
        if not self.final() and len(m["show"]) == 2 and len(m["votes"]) >= 2 and len(picked) == 1:
            m["sweep"] = picked.pop()
            gain[m["sweep"]] += SWEEP * self.round
        m["gain"] = gain
        for pid, pts in gain.items():
            self.players[pid].score += pts
            self.gained[pid] = self.gained.get(pid, 0) + pts
        if self.timer == "off":
            self.deadline = None
            self.at(0, None)
        else:
            self.deadline = None
            self.at(REVEAL, self.times_up)

    def to_lobby(self):
        self.phase = "lobby"
        self.round = 0
        self.order = []
        self.matchups = []
        self.deadline = None
        self.at(0, None)
        for p in [p for p in self.players.values() if not p.connected]:
            del self.players[p.id]

    # ------------------------------------------------------------ what the browsers see

    def matchup_view(self, p):
        """The prompt being voted on, as `p` sees it: names and votes only once it's shown."""
        m = self.matchups[self.cur]
        answers = []
        for pid in m["show"]:
            a = {"text": m["answers"][pid]}
            if self.shown:
                a.update(by=pid, voters=[v for v, to in m["votes"].items() if to == pid], gain=m["gain"].get(pid, 0))
            elif pid == p.id:
                a["mine"] = True
            answers.append(a)
        view = {"prompt": m["prompt"], "answers": answers, "shown": self.shown, "can": self.can_vote(p, m),
                "voted": None, "waiting": [q.id for q in self.players.values()
                                           if self.can_vote(q, m) and q.id not in m["votes"]]}
        if p.id in m["votes"]:
            view["voted"] = m["show"].index(m["votes"][p.id])
        if self.shown:
            view["sweep"] = m["sweep"]
            view["by"] = m["by"]
        return view

    def send_state(self):
        st = {
            "t": "state", "phase": self.phase, "host": self.host, "timer": self.timer, "mix": self.mix,
            "round": self.round, "final": self.final(),
            "players": [{"id": p.id, "name": p.name, "color": p.color, "on": p.connected, "screen": p.screen,
                         "playing": self.playing(p), "score": p.score, "gained": self.gained.get(p.id, 0),
                         "done": self.phase == "answer" and self.playing(p) and self.finished(p.id)}
                        for p in self.players.values()],
            "order": self.order,
            "left": None if self.deadline is None else max(0, round(self.deadline - time.monotonic(), 1)),
        }
        if self.phase == "vote":
            st.update(cur=self.cur, of=len(self.matchups))
        for p in self.players.values():
            if not p.connected:
                continue
            own = dict(st)
            if self.phase == "answer" and self.playing(p):
                own["mine"] = [{"i": i, "prompt": self.matchups[i]["prompt"],
                                "done": p.id in self.matchups[i]["answers"]} for i in self.mine(p.id)]
            elif self.phase == "vote":
                own["m"] = self.matchup_view(p)
            self.send(p, own)


ROOMS = Codes(ROOM_KEEP)
