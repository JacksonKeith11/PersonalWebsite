// Plays a whole game of Punchline in headless browsers: a TV-sized screen makes the room, three
// players join by code (two of them phone-sized), the first to join starts it with the timer off,
// everyone answers by typing and votes by tapping, one player reloads mid-round and must get their
// prompts back, the host moves through the results and scores to the final and back to the lobby.
// Fails if a page throws or logs an error, or any step doesn't happen in time. About 20 s.
//
//     node tools/punchline-smoke.js [http://localhost:8080]    against a running server
//     node tools/punchline-smoke.js --serve                    starts its own (tools/check-all.sh does this)
//     ... --shots <folder>                                     also saves a screenshot of each screen
//
// With --serve it exits 77 ("skipped") when Playwright or its browser isn't installed here.
const { spawn } = require('child_process');
const net = require('net');
const path = require('path');

const args = process.argv.slice(2);
const SERVE = args.includes('--serve');
const SHOTS = args.includes('--shots') ? args[args.indexOf('--shots') + 1] : null;
let BASE = args.find(a => a.startsWith('http')) || 'http://localhost:8080';
const skip = why => { console.log('skipped: ' + why); process.exit(77); };

let chromium;
try { ({ chromium } = require('playwright')); } catch (e) { if (SERVE) skip('Playwright is not installed'); throw e; }

const freePort = () => new Promise(res => {
  const s = net.createServer();
  s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); });
});

async function serve() {
  const port = await freePort();
  const os = require('os'), fs = require('fs');
  const data = fs.mkdtempSync(path.join(os.tmpdir(), 'punchline-smoke-'));
  const proc = spawn('python3', ['-m', 'uvicorn', 'app.main:app', '--port', String(port), '--log-level', 'warning'],
    { cwd: path.join(__dirname, '..'), env: { ...process.env, DATA_DIR: data }, stdio: ['ignore', 'inherit', 'inherit'] });
  BASE = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 80; i++) {
    try { const r = await fetch(BASE + '/healthz'); if (r.ok) return proc; } catch (e) { /* not up yet */ }
    await new Promise(r => setTimeout(r, 250));
  }
  proc.kill();
  throw new Error('the server did not start');
}

(async () => {
  const server = SERVE ? await serve() : null;
  let browser;
  try { browser = await chromium.launch(); } catch (e) {
    if (server) server.kill();
    if (SERVE) skip("Playwright's browser is not installed");
    throw e;
  }
  const problems = [];
  let code = 1;
  setTimeout(() => { console.log('FAILED: still running after two minutes'); if (server) server.kill(); process.exit(1); }, 120000).unref();

  const open = async (who, url, kind = 'desk') => {
    // its own storage: a separate player
    const ctx = await browser.newContext(
      kind === 'phone' ? { viewport: { width: 390, height: 780 }, hasTouch: true, isMobile: true }
        : kind === 'tv' ? { viewport: { width: 1600, height: 900 } } : { viewport: { width: 1100, height: 800 } });
    const p = await ctx.newPage();
    p.who = who;
    p.on('pageerror', e => problems.push(`${who}: ${e.message}`));
    p.on('console', m => { if (m.type() === 'error' && !m.text().includes('Failed to load resource')) problems.push(`${who}: ${m.text()}`); });
    p.setDefaultTimeout(10000);
    await p.goto(url);
    return p;
  };
  const shot = async (p, name) => {
    if (!SHOTS) return;
    await p.waitForTimeout(400);  // let the cards fade in
    await p.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: true });
  };
  const state = p => p.evaluate(() => window.punchline.S.st);

  // Answer every prompt this page has, by typing.
  const answerAll = async p => {
    for (let k = 0; k < 2; k++) {
      const st = await state(p);
      const todo = (st.mine || []).filter(x => !x.done).length;
      if (!todo || st.phase !== 'answer') return;
      await p.waitForSelector('#write:not([hidden])');
      const prompt = await p.textContent('#write-prompt');
      await p.fill('#write-text', `${p.who} on ${prompt.slice(0, 20)}`);
      await p.click('#write button[type=submit]');
      await p.waitForFunction(n => {
        const st = window.punchline.S.st;
        return st.phase !== 'answer' || (st.mine || []).filter(x => !x.done).length < n;
      }, todo);
    }
  };

  try {
    // The TV makes the room.
    const tv = await open('TV', `${BASE}/games/punchline?debug`, 'tv');
    await shot(tv, '1-menu');
    await tv.click('#tv-create');
    await tv.waitForSelector('#lobby:not([hidden])');
    if (!await tv.evaluate(() => document.body.classList.contains('tv'))) throw new Error('the TV page is not in TV mode');
    const room = (await tv.textContent('#tv-code')).trim();
    if (!/^[A-Z]{4}$/.test(room)) throw new Error(`odd room code "${room}"`);
    if (!tv.url().includes('&tv')) throw new Error('the TV lost ?tv from its address');

    // Three players join by code: the first is the host.
    const join = async (who, kind) => {
      const p = await open(who, `${BASE}/games/punchline?debug`, kind);
      await p.fill('#name', who);
      await p.fill('#code', room);
      await p.click('#join');
      await p.waitForSelector('#lobby:not([hidden])');
      return p;
    };
    const ada = await join('Ada', 'phone');
    const bo = await join('Bo', 'desk');
    const cy = await join('Cy', 'phone');
    const all = [ada, bo, cy];
    await tv.waitForFunction(() => document.querySelectorAll('#seats li').length === 3);
    if (await tv.isVisible('#start')) throw new Error('the TV was offered the Start button');
    if (await bo.isVisible('#start')) throw new Error('a guest was offered the Start button');
    if (!await ada.isVisible('#start')) throw new Error('the first player to join is not the host');
    await ada.selectOption('#timer', 'off');
    if (await cy.inputValue('#mix') !== 'mixed') throw new Error('the prompts are not clean and spicy by default');
    await ada.selectOption('#mix', 'clean');
    await cy.waitForFunction(() => document.getElementById('timer').value === 'off' && document.getElementById('mix').value === 'clean');
    await shot(tv, '2-lobby-tv');
    await shot(ada, '2-lobby-phone');
    await ada.click('#start');

    let prompts = 0;
    for (let round = 1; round <= 3; round++) {
      for (const p of [...all, tv]) await p.waitForFunction(r => window.punchline.S.st?.phase === 'answer' && window.punchline.S.st.round === r, round);
      if (round === 1) {
        await shot(ada, '3-answer-phone');
        await shot(tv, '3-answer-tv');
        // Bo answers one, reloads, and must get the other one back.
        await bo.waitForSelector('#write:not([hidden])');
        await bo.fill('#write-text', 'Before the reload');
        await bo.click('#write button[type=submit]');
        await bo.waitForFunction(() => window.punchline.S.st.mine.some(x => x.done));
        await bo.reload();
        await bo.waitForSelector('#write:not([hidden])');
        const mine = (await state(bo)).mine;
        if (mine.length !== 2 || mine.filter(x => x.done).length !== 1) throw new Error('Bo lost their prompts on reload');
      }
      for (const p of all) await answerAll(p);
      // Voting: whoever can, taps the first answer they're offered.
      for (;;) {
        await tv.waitForFunction(() => ['vote', 'scores', 'over'].includes(window.punchline.S.st.phase));
        const st = await state(tv);
        if (st.phase !== 'vote') break;
        const cur = st.cur;
        if (!st.m.shown) {
          for (const p of all) {
            await p.waitForFunction(c => window.punchline.S.st.cur === c, cur);
            const mine = await state(p);
            if (mine.m.shown) break;
            if (mine.m.can && mine.m.voted == null) {
              if (round === 1 && cur === 0) await shot(p, `4-vote-${p.who}`);
              await p.click('#answers button.card');
            }
          }
          if (round === 3) await shot(tv, '4-final-tv');
        }
        await tv.waitForFunction(c => window.punchline.S.st.cur === c && window.punchline.S.st.m.shown, cur);
        await ada.waitForFunction(c => window.punchline.S.st.cur === c && window.punchline.S.st.m.shown, cur);
        const names = await tv.$$eval('#answers .by', els => els.length);
        if (!names) throw new Error('the result shows nobody\'s name');
        if (round === 1 && cur === 0) { await shot(tv, '5-result-tv'); await shot(ada, '5-result-phone'); }
        prompts++;
        await ada.click('#next');
        await tv.waitForFunction(c => window.punchline.S.st.phase !== 'vote' || window.punchline.S.st.cur !== c, cur);
      }
      if (round < 3) {
        await tv.waitForSelector('#scores:not([hidden])');
        if (round === 1) { await shot(tv, '6-scores-tv'); }
        await ada.click('#next-round');
      }
    }
    for (const p of all) await p.waitForSelector('#over-bar:not([hidden])');
    await tv.waitForFunction(() => / wins?!$/.test(document.getElementById('scores-title').textContent));
    await shot(tv, '7-over-tv');
    await shot(cy, '7-over-phone');
    const total = (await state(tv)).players.reduce((n, p) => n + p.score, 0);
    if (!total) throw new Error('nobody scored anything');
    await ada.click('#again');
    for (const p of [...all, tv]) await p.waitForSelector('#lobby:not([hidden])');
    if ((await state(bo)).players.filter(p => !p.screen).length !== 3) throw new Error('someone was lost on the way back to the lobby');

    // A room that doesn't exist.
    const lost = await open('Dee', `${BASE}/games/punchline?room=QQQQ`);
    await lost.fill('#name', 'Dee');
    await lost.click('#join');
    await lost.waitForFunction(() => document.getElementById('status').textContent.includes('no room'));

    if (problems.length) throw new Error('page errors:\n  ' + problems.join('\n  '));
    console.log(`ok: a TV and three players played a whole game; ${prompts} prompts voted on, ${total} points scored`);
    code = 0;
  } catch (e) {
    console.log('FAILED: ' + e.message + ((e.stack || '').split('\n').find(l => l.includes('smoke.js')) || ''));
    if (problems.length) console.log('page errors:\n  ' + problems.join('\n  '));
  }
  await browser.close();
  if (server) server.kill();
  process.exit(code);
})();
