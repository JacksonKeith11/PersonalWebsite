"""Plays Punchline headlessly, with pretend browsers, and checks it holds together.

    python3 tools/punchline-check.py

Games of 3 to 8 players are played to the end: in rounds one and two every player must answer
exactly two prompts, against two different people, and every prompt must go to two players; nobody
may vote on their own head-to-head or for their own answer, the TV may not vote, the audience may,
and the points must add up. Then the awkward cases: a player who runs out of time, one who leaves
and comes back, the host leaving, prompts naming a player, and playing again.
"""

import asyncio
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.punchline import game  # noqa: E402
from app.punchline.prompts import PROMPTS, SPICY  # noqa: E402
from app.rooms import Refused  # noqa: E402


class Browser:
    """A pretend player (or TV): joins a room and remembers the latest of each kind of message."""

    def __init__(self, room, name, screen=False):
        self.queue = asyncio.Queue(maxsize=500)
        self.name = name
        self.screen = screen
        self.token = f"token-{name}-{random.random()}"
        self.last = {}
        self.join(room)

    def join(self, room):
        self.room = room
        self.p = room.join(self.queue, self.name, self.token, "tab", self.screen)
        self.read()

    def read(self):
        while not self.queue.empty():
            text = self.queue.get_nowait()
            if text is not None:
                m = json.loads(text)
                self.last[m["t"]] = m
        return self.last

    @property
    def st(self):
        return self.read()["state"]

    def do(self, **msg):
        self.room.handle(self.p, msg)

    def drop(self):
        self.room.leave(self.p, self.queue)

    def answer_all(self):
        for x in self.st.get("mine", []):
            if not x["done"]:
                self.do(t="answer", i=x["i"], text=f"{self.name}'s answer to {x['i']}")

    def vote(self, pick=None):
        st = self.st
        m = st.get("m")
        if st["phase"] != "vote" or not m or m["shown"] or not m["can"] or m["voted"] is not None:
            return None
        options = [i for i, a in enumerate(m["answers"]) if not a.get("mine")]
        a = options[0] if pick is None else pick
        self.do(t="vote", cur=st["cur"], a=a)
        return a


def check_pairings(room):
    n = len(room.order)
    if room.final():
        assert len(room.matchups) == 1 and sorted(room.matchups[0]["by"]) == sorted(room.order)
        return
    assert len(room.matchups) == n
    for pid in room.order:
        mine = room.mine(pid)
        assert len(mine) == 2, (pid, mine)
        faced = {q for i in mine for q in room.matchups[i]["by"] if q != pid}
        assert len(faced) == (1 if n == 2 else 2), faced
    assert all(len(set(m["by"])) == 2 for m in room.matchups)
    prompts = [m["prompt"] for m in room.matchups]
    assert len(set(prompts)) == len(prompts)


def play_out(room, browsers, tv=None, fan=False):
    """Play from the lobby to the final scores, checking the rules as it goes. With `fan`, someone
    arrives once it's started and votes with the audience."""
    host = next(b for b in browsers if b.p.id == room.host)
    host.do(t="start")
    assert room.phase == "answer", room.phase
    audience = [Browser(room, "Fan")] if fan else []
    assert all(not room.playing(a.p) and "mine" not in a.st for a in audience)
    expected = {b.p.id: 0 for b in browsers}
    for rnd in range(1, game.ROUNDS + 1):
        assert room.round == rnd and room.phase == "answer"
        check_pairings(room)
        assert "mine" not in tv.st if tv else True
        for b in browsers:
            mine = b.st["mine"]
            assert len(mine) == (1 if rnd == game.ROUNDS else 2)
            b.answer_all()
        assert room.phase == "vote", room.phase
        seen = 0
        while room.phase == "vote":
            m = room.matchups[room.cur]
            st = host.st
            assert st["m"]["prompt"] == m["prompt"] and len(st["m"]["answers"]) == len(m["by"])
            # Nobody knows who wrote what until it's shown.
            assert all("by" not in a for a in st["m"]["answers"])
            if tv:
                tvst = tv.st["m"]
                assert not tvst["can"]
                tv.do(t="vote", cur=room.cur, a=0)
                assert tv.p.id not in m["votes"]
            for b in browsers + list(audience):
                own = b.p.id in m["by"]
                if own and not room.final():
                    assert not b.st["m"]["can"]
                    b.do(t="vote", cur=room.cur, a=0)
                    b.do(t="vote", cur=room.cur, a=1)
                    assert b.p.id not in m["votes"], "voted on their own head-to-head"
                    continue
                if room.final():
                    mine_at = m["show"].index(b.p.id) if b.p.id in m["show"] else None
                    if mine_at is not None:
                        b.do(t="vote", cur=room.cur, a=mine_at)
                        assert b.p.id not in m["votes"], "voted for their own answer"
                b.vote()
                if room.shown:
                    break
            assert room.shown, "everyone voted but nothing was shown"
            for voter, author in m["votes"].items():
                expected[author] += game.POINTS * rnd
                assert author != voter
            if m["sweep"]:
                expected[m["sweep"]] += game.SWEEP * rnd
            shown = host.st["m"]
            assert shown["shown"] and all("by" in a for a in shown["answers"])
            seen += 1
            non_host = next(b for b in browsers if b is not host)
            non_host.do(t="next")
            assert room.shown, "a guest moved the game on"
            host.do(t="next")
        assert seen == len(room.matchups)
        for b in browsers:
            assert b.p.score == expected[b.p.id], (b.name, b.p.score, expected[b.p.id])
        if rnd < game.ROUNDS:
            assert room.phase == "scores", room.phase
            host.do(t="next")
    assert room.phase == "over", room.phase
    for a in audience:
        assert a.p.score == 0
        a.drop()
        assert a.p.id not in room.players


async def main():
    for prompts in (PROMPTS, SPICY):
        assert len(prompts) >= 2 * game.MAX_PLAYERS + 1
        assert all(len(p) <= 120 for p in prompts), "a prompt is too long for a phone"
    both = PROMPTS + SPICY
    assert len(set(both)) == len(both), "a prompt is in the lists twice"

    for n in range(game.MIN_PLAYERS, game.MAX_PLAYERS + 1):
        room = game.Room("TEST")
        tv = Browser(room, "the tv", screen=True)
        assert room.host is None
        browsers = [Browser(room, f"P{i}") for i in range(n)]
        assert room.host == browsers[0].p.id and tv.p.name == "TV"
        play_out(room, browsers, tv, fan=n == 3)
        browsers[0].do(t="again")
        assert room.phase == "lobby" and len(room.players) == n + 1
        play_out(room, browsers, tv, fan=n == 4)
        browsers[0].do(t="again")

    # Too few players: no game. The TV doesn't count.
    room = game.Room("TEST")
    tv = Browser(room, "tv", screen=True)
    a, b = Browser(room, "A"), Browser(room, "B")
    a.do(t="start")
    assert room.phase == "lobby"
    tv.do(t="start")
    assert room.phase == "lobby"
    # The same name twice, and only the host may start or change the timer.
    c = Browser(room, "A")
    assert c.p.name == "A 2"
    b.do(t="start")
    b.do(t="timer", v="off")
    assert room.phase == "lobby" and room.timer == "normal"
    a.do(t="timer", v="relaxed")
    assert room.timer == "relaxed" and a.st["timer"] == "relaxed"
    a.do(t="start")
    assert room.phase == "answer" and a.st["left"] > 100

    # Answers that aren't answers, or aren't yours, are ignored.
    theirs = next(i for i, m in enumerate(room.matchups) if a.p.id not in m["by"])
    a.do(t="answer", i=theirs, text="not mine")
    a.do(t="answer", i=99, text="no such prompt")
    a.do(t="answer", i="0", text="a string")
    a.do(t="answer", i=room.mine(a.p.id)[0], text="   ")
    assert not any(a.p.id in m["answers"] for m in room.matchups)
    a.do(t="answer", i=room.mine(a.p.id)[0], text="x" * 500)
    assert room.matchups[room.mine(a.p.id)[0]]["answers"][a.p.id] == "x" * game.ANSWER_LEN
    # A leaves and comes back to the same seat and prompts.
    a.drop()
    assert room.playing(a.p) and not a.p.connected and room.host != a.p.id
    a.last.clear()
    a.join(room)
    assert [x["done"] for x in a.st["mine"]] == [True, False]
    # B and C answer; A runs out of time: their second prompt goes to the vote with one answer.
    b.answer_all(), c.answer_all()
    assert room.phase == "answer"
    room.times_up()
    assert room.phase == "vote"
    host = next(x for x in (a, b, c) if x.p.id == room.host)
    left_alone = room.mine(a.p.id)[1]
    while room.phase == "vote":
        if room.cur == left_alone:
            assert room.shown and room.matchups[room.cur]["gain"] == {room.matchups[room.cur]["show"][0]: 100}
        elif not room.shown:
            host.do(t="hurry")  # the host stops the vote
            assert room.shown
        host.do(t="next")
    assert room.phase == "scores"

    # Prompts that name a player name someone else.
    room = game.Room("TEST")
    names = [Browser(room, f"N{i}") for i in range(4)]
    game_prompts = game.PROMPTS
    game.PROMPTS = ["About {name} number %d" % i for i in range(20)]
    try:
        names[0].do(t="start")
        for m in room.matchups:
            named = m["prompt"].split()[1]
            assert named not in {room.players[pid].name for pid in m["by"]}, m
    finally:
        game.PROMPTS = game_prompts
    # A room runs out of fresh prompts and starts the list again.
    room.mix = "clean"
    room.used = set(PROMPTS)
    room.pick_prompt([])
    assert len(room.used) == 1

    # Both lists by default; only the host changes that, and only in the lobby.
    room = game.Room("TEST")
    four = [Browser(room, f"S{i}") for i in range(4)]
    assert room.mix == "mixed" and four[0].st["mix"] == "mixed"
    four[1].do(t="mix", v="spicy")
    four[0].do(t="mix", v="filthy")
    assert room.mix == "mixed"
    four[0].do(t="mix", v="spicy")
    assert room.mix == "spicy" and four[2].st["mix"] == "spicy"
    four[0].do(t="start")
    four[0].do(t="mix", v="clean")
    assert room.mix == "spicy"
    named = [p.name for p in room.players.values()]
    unnamed = lambda q: any(q == s.replace("{name}", n) for s in SPICY for n in named)  # noqa: E731
    assert all(m["prompt"] in SPICY or unnamed(m["prompt"]) for m in room.matchups)
    room.mix = "mixed"
    room.used = set(PROMPTS) | set(SPICY)
    room.pick_prompt([])
    assert len(room.used) == 1, "running out of the mixed list didn't start it again"

    # Everyone leaves mid-vote: the clock running out waits for someone to come back.
    room = game.Room("TEST")
    trio = [Browser(room, f"T{i}") for i in range(3)]
    trio[0].do(t="start")
    for x in trio:
        x.answer_all()
    assert room.phase == "vote"
    for x in trio:
        x.drop()
    cur = room.cur
    room.times_up()
    assert room.phase == "vote" and room.cur == cur and room.empty_since is not None

    # A full room turns people away.
    room = game.Room("TEST")
    for i in range(game.MAX_IN_ROOM):
        Browser(room, f"W{i}")
    try:
        Browser(room, "one too many")
        raise AssertionError("a full room let someone in")
    except Refused:
        pass
    print("ok")


asyncio.run(main())
