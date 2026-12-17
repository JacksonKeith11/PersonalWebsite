// Punchline in the browser: the menu and lobby (shared/lobby.js), answering this round's prompts,
// voting on each prompt's answers, and the scores. The server sends the room's state whenever it
// changes, with this person's own prompts in it. A page joined as the TV (`?tv`) shows the same
// screens in big type and never answers or votes.

import { person, startRoom } from '../../shared/lobby.js?v=2';

const $ = id => document.getElementById(id);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};

const params = new URLSearchParams(location.search);
let tv = params.has('tv');

const S = {
  cfg: {},
  st: null,           // the room's state
  deadline: null,     // performance.now() when the clock runs out
  writing: null,      // the prompt on screen to answer: "round:i"
  sent: new Set(),    // answers sent ("round:i"), before the server says so
  timedOut: null,     // the prompt already handed in because the clock ran out
  drawn: null,        // what the vote screen is showing
};

function show(screen) {
  for (const id of ['menu', 'lobby', 'game']) $(id).hidden = id !== screen;
}

const room = startRoom({
  key: 'punchline', path: '/games/punchline', title: 'Punchline', show, auto: !tv,
  extra: () => (tv ? { screen: true } : {}),
  onMessage: m => {
    if (m.t === 'welcome') {
      S.cfg = m;
      tv = m.screen;
      document.body.classList.toggle('tv', tv);
      if (tv) history.replaceState(null, '', `/games/punchline?room=${m.code}&tv`);
    } else if (m.t === 'state') {
      if (m.phase === 'lobby') { S.sent.clear(); S.writing = S.timedOut = S.drawn = null; }
      S.st = m;
      S.deadline = m.left != null ? performance.now() + m.left * 1000 : null;
      render();
    }
  },
});
const send = m => room.send(m);

// A TV joining an existing room comes straight in, with no name needed.
const code = (params.get('room') || '').toUpperCase().slice(0, 4);
if (tv && code) room.connect({ room: code });
$('tv-create').addEventListener('click', () => {
  tv = true;
  room.connect({ create: true });
});

// ---------------------------------------------------------------- drawing the page from the state

const player = id => S.st.players.find(p => p.id === id);
const nameOf = id => player(id)?.name || 'Someone';
const isHost = () => S.st.host === room.you;
const players = () => S.st.players.filter(p => !p.screen);
const pts = n => `${n.toLocaleString()} point${n === 1 ? '' : 's'}`;

function render() {
  const st = S.st;
  document.body.classList.toggle('host', isHost());
  if (st.phase === 'lobby') { show('lobby'); renderLobby(); return; }
  show('game');
  $('game-code').textContent = room.code;
  $('round').textContent = st.final ? 'Final round' : `Round ${st.round} of ${S.cfg.rounds - 1}`;
  for (const id of ['write', 'waiting', 'vote', 'scores']) $(id).hidden = true;
  if (st.phase === 'answer') renderAnswer();
  else if (st.phase === 'vote') renderVote();
  else renderScores();
  tick();
}

function renderLobby() {
  const st = S.st, all = players(), n = all.length, { min, max } = S.cfg;
  const link = `${location.origin}/games/punchline`;
  $('room-code').textContent = room.code;
  $('tv-code').textContent = room.code;
  $('tv-url').textContent = `${location.host}/games/punchline`;
  $('tv-link').href = `${link}?room=${room.code}&tv`;
  $('count').textContent = `${n} of ${max}`;
  $('seats').replaceChildren(...all.map(p => person(p, room.you, p.id === st.host ? 'Host' : '')));
  const screens = st.players.filter(p => p.screen && p.on).length;
  $('screens').textContent = [screens ? 'The TV is connected.' : '',
    { mixed: 'Spicy prompts are on (adults only).', spicy: 'Only spicy prompts (adults only).', clean: 'Clean prompts only.' }[st.mix] || ''].join(' ').trim();
  $('timer').value = st.timer;
  $('timer').disabled = !isHost();
  $('mix').value = st.mix;
  $('mix').disabled = !isHost();
  $('start').disabled = n < min;
  $('lobby-note').textContent =
    !n ? 'Waiting for players to join.'
      : n < min ? `Needs at least ${min} players: ${min - n} more to go.`
        : n > max ? `Only the first ${max} to join will play; the rest vote with the audience.`
          : isHost() ? 'A game is two rounds and a final, about fifteen minutes.'
            : `Waiting for ${nameOf(st.host)} to start the game.`;
}

// ---------------------------------------------------------------- answering

function renderAnswer() {
  const st = S.st, mine = st.mine || [];
  const todo = mine.filter(x => !x.done && !S.sent.has(`${st.round}:${x.i}`));
  const next = todo[0];
  $('write').hidden = !next;
  $('waiting').hidden = !!next;
  if (next) {
    const key = `${st.round}:${next.i}`;
    if (S.writing !== key) {
      S.writing = key;
      $('write-prompt').textContent = next.prompt;
      $('write-text').value = '';
      $('write-text').maxLength = S.cfg.len;
      $('write-count').textContent = mine.length > 1 ? `Prompt ${mine.length - todo.length + 1} of ${mine.length}` : 'Everyone answers this one';
      $('write-left').textContent = '';
      window.scrollTo(0, 0);
      if (!matchMedia('(pointer: coarse)').matches) $('write-text').focus();
    }
    return;
  }
  const order = st.order.map(player);
  const slow = order.filter(p => !p.done);
  const playing = !!mine.length;
  $('waiting-title').textContent = playing ? 'Sent!' : st.final ? 'The final prompt is out' : 'Everyone is writing';
  $('waiting-note').textContent = playing
    ? (slow.length ? 'Waiting for everyone else to finish.' : 'Everyone is done.')
    : tv ? 'Answer the prompts on your phones.' : "You'll get to vote once the answers are in.";
  $('progress').replaceChildren(...order.map(p =>
    person(p, room.you, p.done ? 'Done' : p.on ? 'Writing…' : 'Away')));
  [...$('progress').children].forEach((li, i) => { if (order[i].done) li.querySelector('.tag').classList.add('done'); });
  $('hurry-answers').hidden = !slow.length || !order.some(p => p.done);
}

function sendAnswer() {
  const [round, i] = (S.writing || '').split(':').map(Number);
  const text = $('write-text').value.trim();
  if (!S.writing || round !== S.st.round) return;
  if (!text) { $('write-text').focus(); return; }
  send({ t: 'answer', i, text });
  S.sent.add(S.writing);
  S.writing = null;
  renderAnswer();
}
$('write').addEventListener('submit', e => { e.preventDefault(); sendAnswer(); });
$('write-text').addEventListener('input', () => {
  const left = S.cfg.len - $('write-text').value.length;
  $('write-left').textContent = left <= 15 ? `${left} characters left` : '';
});
$('hurry-answers').addEventListener('click', () => send({ t: 'hurry' }));

// ---------------------------------------------------------------- voting

function renderVote() {
  const st = S.st, m = st.m;
  $('vote').hidden = false;
  $('vote-count').textContent = st.final ? 'The final' : `Prompt ${st.cur + 1} of ${st.of}`;
  $('vote-prompt').textContent = m.prompt;
  const key = `${st.round}:${st.cur}:${m.shown}:${m.voted}:${m.can}`;
  if (S.drawn !== key) {
    S.drawn = key;
    $('answers').replaceChildren(...m.answers.map((a, i) => answerCard(a, i, m)));
  }
  const top = m.shown ? Math.max(...m.answers.map(a => a.voters.length)) : 0;
  [...$('answers').children].forEach((li, i) => {
    li.classList.toggle('won', m.shown && top > 0 && m.answers[i].voters.length === top);
  });
  $('sweep').hidden = !(m.shown && m.sweep);
  if (m.shown && m.sweep) $('sweep').textContent = `Clean sweep for ${nameOf(m.sweep)}! +${(100 * st.round).toLocaleString()} bonus`;

  const waiting = m.waiting.length;
  let note;
  if (m.shown) note = isHost() || st.timer === 'off' ? '' : 'Next one in a moment…';
  else if (tv) note = waiting ? `Vote on your phones. Waiting for ${waiting} vote${waiting === 1 ? '' : 's'}.` : '';
  else if (m.voted != null) note = waiting ? `Vote in. Waiting for ${waiting} more.` : 'Vote in.';
  else if (!m.can) note = "This one's yours, so you can't vote on it. Fingers crossed.";
  else note = st.final ? 'Tap your favourite (not your own).' : 'Tap the one you like more.';
  $('vote-note').textContent = note;
  $('hurry-votes').hidden = m.shown || !waiting || (m.can && m.voted == null);  // after the host's own vote
  $('next').hidden = !m.shown;
  $('next').textContent = st.cur + 1 < st.of ? 'Next prompt' : st.final ? 'Final scores' : 'See the scores';
}

function answerCard(a, i, m) {
  const li = el('li', 'answer');
  const open = !tv && !m.shown && m.can && m.voted == null && !a.mine;
  const body = el(open ? 'button' : 'div', 'card');
  if (open) {
    body.type = 'button';
    body.addEventListener('click', () => {
      send({ t: 'vote', cur: S.st.cur, a: i });
      S.st.m.voted = i;
      renderVote();
    });
  }
  body.append(el('span', 'said', a.text));
  if (!m.shown && m.voted === i) body.append(el('span', 'tag mine', 'Your vote'));
  if (!m.shown && a.mine) body.append(el('span', 'tag mine', 'Yours'));
  if (m.shown) {
    const who = el('span', 'by');
    const dot = el('span', 'dot');
    dot.style.setProperty('--c', player(a.by)?.color || '#999');
    who.append(dot, el('span', '', nameOf(a.by)));
    who.append(el('span', 'gain', a.gain ? `+${a.gain.toLocaleString()}` : ''));
    body.append(who);
    const n = a.voters.length;
    const votes = el('span', 'voters', m.answers.length === 1 ? 'The only answer: wins by default'
      : n ? `${n} vote${n === 1 ? '' : 's'}: ${a.voters.map(nameOf).join(', ')}` : 'No votes');
    body.append(votes);
  }
  li.append(body);
  return li;
}

$('hurry-votes').addEventListener('click', () => send({ t: 'hurry' }));
$('next').addEventListener('click', () => send({ t: 'next' }));

// ---------------------------------------------------------------- scores

function renderScores() {
  const st = S.st, over = st.phase === 'over';
  $('scores').hidden = false;
  const ranked = st.order.map(player).sort((a, b) => b.score - a.score);
  const best = ranked[0]?.score ?? 0;
  const winners = ranked.filter(p => p.score === best).map(p => p.name);
  $('scores-title').textContent = !over ? `Scores after round ${st.round}`
    : winners.length > 1 ? `${winners.slice(0, -1).join(', ')} and ${winners.at(-1)} win!` : `${winners[0]} wins!`;
  $('board').replaceChildren(...ranked.map((p, i) => {
    const li = el('li', p.score === best && over ? 'top' : '');
    if (!p.on) li.classList.add('off');
    li.append(el('span', 'place', String(ranked.findIndex(q => q.score === p.score) + 1)));
    const dot = el('span', 'dot');
    dot.style.setProperty('--c', p.color);
    li.append(dot, el('span', 'name', p.name + (p.id === room.you ? ' (you)' : '')));
    li.append(el('span', 'gained', p.gained ? `+${p.gained.toLocaleString()}` : ''));
    li.append(el('span', 'score', p.score.toLocaleString()));
    return li;
  }));
  $('next-round').hidden = over;
  $('next-round').textContent = st.round + 1 === S.cfg.rounds ? 'On to the final' : 'Next round';
  $('over-bar').hidden = !over;
  $('scores-note').textContent = isHost() ? (over ? '' : `Next round's votes are worth ${pts(100 * (st.round + 1))} each.`)
    : over ? `${nameOf(st.host)} can start another game.` : `Waiting for ${nameOf(st.host)} to start the next round.`;
}

$('next-round').addEventListener('click', () => send({ t: 'next' }));
$('again').addEventListener('click', () => send({ t: 'again' }));

// ---------------------------------------------------------------- the lobby's controls, and the clock

$('timer').addEventListener('change', () => send({ t: 'timer', v: $('timer').value }));
$('mix').addEventListener('change', () => send({ t: 'mix', v: $('mix').value }));
$('start').addEventListener('click', () => send({ t: 'start' }));

// When the clock runs out on an answer, send whatever is in the box.
function tick() {
  const st = S.st, clock = $('clock');
  if (!st || st.phase === 'lobby' || S.deadline == null) { clock.hidden = true; return; }
  const left = Math.max(0, Math.ceil((S.deadline - performance.now()) / 1000));
  clock.hidden = false;
  clock.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
  clock.classList.toggle('low', left <= 10);
  if (left > 0 || st.phase !== 'answer' || !S.writing || S.timedOut === S.writing) return;
  S.timedOut = S.writing;
  if ($('write-text').value.trim()) sendAnswer();
}
setInterval(tick, 250);

if (room.debug) window.punchline = { S, send, room };
