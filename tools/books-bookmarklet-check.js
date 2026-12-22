// The "Import to Library" bookmarklet (grab in app/static/books/library.js), run on a made-up Royal
// Road page in a real browser with its popup blocker on. Nothing is fetched from Royal Road.
//
//     node tools/books-bookmarklet-check.js --serve    (tools/check-all.sh does this)
//     ... --shots <folder>                              also saves screenshots of the box
//
// Exits 77 ("skipped") when Playwright or its browser isn't installed here.
const { spawn } = require('child_process');
const fs = require('fs');
const net = require('net');
const os = require('os');
const path = require('path');

const args = process.argv.slice(2);
const SHOTS = args.includes('--shots') ? args[args.indexOf('--shots') + 1] : null;
const skip = why => { console.log('skipped: ' + why); process.exit(77); };
let chromium;
try { ({ chromium } = require('playwright')); } catch (e) { skip('Playwright is not installed'); }

const SITE = 'https://www.royalroad.com';
const [DIRECT, STRICT, CANCELLED, BAD_KEY] = ['101', '102', '103', '104'];
// The library is on localhost here, which Chromium asks about; the real one is a public site.
const PERMISSIONS = ['local-network-access'];
const storyPath = id => `/fiction/${id}/a-made-up-story`;
const story = (id, bookmarklet) => {
  const chapters = [1, 2].map(n => ({ id: n, title: `Chapter ${n}`, url: `${storyPath(id)}/chapter/${n}/chapter-${n}` }));
  return `<!doctype html><html><head><title>Story</title></head><body><div class="fic-header"><h1>Made-up Story ${id}</h1></div>
<script>
window.chapters = ${JSON.stringify(chapters)};
</script>
${bookmarklet ? `<script>(0, eval)(${JSON.stringify(bookmarklet)})</script>` : ''}</body></html>`;
};
const chapter = '<!doctype html><html><body><div class="chapter-inner chapter-content"><p>Once upon a time.</p></div></body></html>';

const freePort = () => new Promise(res => {
  const s = net.createServer();
  s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); });
});
const check = (ok, what) => { if (!ok) throw new Error(what); console.log('ok    ' + what); };

(async () => {
  const data = fs.mkdtempSync(path.join(os.tmpdir(), 'books-check-'));
  let server, browser, code = 1;
  try {
    // Playwright turns the popup blocker off by default, and its headless shell hasn't got one:
    // `channel` picks the full browser.
    try { browser = await chromium.launch({ channel: 'chromium', ignoreDefaultArgs: ['--disable-popup-blocking'] }); } catch (e) { skip("Playwright's browser is not installed"); }
    const port = await freePort();
    const base = `http://localhost:${port}`;
    server = spawn('python3', ['-m', 'uvicorn', 'app.main:app', '--port', String(port), '--log-level', 'warning'],
      { cwd: path.join(__dirname, '..'), env: { ...process.env, DATA_DIR: data, BOOKS_DIR: path.join(data, 'books') }, stdio: ['ignore', 'inherit', 'inherit'] });
    for (let i = 0; ; i++) {
      try { if ((await fetch(base + '/healthz')).ok) break; } catch (e) { /* not up yet */ }
      if (i > 80) throw new Error('the server did not start');
      await new Promise(r => setTimeout(r, 250));
    }

    const ctx = await browser.newContext({ viewport: { width: 390, height: 700 }, permissions: PERMISSIONS });
    ctx.setDefaultTimeout(12000);
    await ctx.addCookies([{ name: 'books_user', value: 'checker', url: base }]);
    const library = await ctx.newPage();
    await library.goto(base + '/books');
    const link = library.locator('#bookmarklet');
    const bookmarklet = decodeURIComponent((await link.getAttribute('href')).replace(/^javascript:/, ''));
    check(!bookmarklet.includes('checker'), "the bookmark doesn't hold the username");

    // The page runs the bookmarklet itself, so no click stands behind it, as in Safari.
    await ctx.route(SITE + '/**', route => {
      const p = new URL(route.request().url()).pathname;
      const id = p.split('/')[2];
      const headers = id === STRICT ? { 'Content-Security-Policy': "connect-src 'self'" } : {};
      const body = p.includes('/chapter/') ? chapter : story(id, id === BAD_KEY ? bookmarklet.replace(/"[^"]*"\)$/, '"nope")') : bookmarklet);
      return route.fulfill({ contentType: 'text/html; charset=utf-8', headers, body });
    });
    const start = async id => {
      const page = await ctx.newPage();
      page.popups = 0;
      page.on('popup', () => page.popups++);
      page.box = page.locator('#import-to-library');
      await page.goto(SITE + storyPath(id));
      return page;
    };
    const says = async (page, where, text) => where.getByText(text).waitFor().catch(async () => {
      throw new Error(`expected ${text}, but ${page.url()} says: ${await page.locator('body').innerText()}`);
    });
    const shot = (page, name) => SHOTS && page.screenshot({ path: path.join(SHOTS, name + '.png') });

    await Promise.all([
      (async () => {
        const page = await start(DIRECT);
        await says(page, page.box, /^Fetching page 2 of 2/);
        await shot(page, 'fetching');
        await says(page, page.box, /^Added “Made-up Story/);
        await shot(page, 'added');
        check(page.popups === 0, 'a story imports from its own page, with no popup');
        await page.reload();
        await says(page, page.box, /has no new chapters/);
        check(true, 'importing it again finds nothing new');
      })(),
      (async () => {
        const page = await start(STRICT);
        const go = page.box.getByText('Continue', { exact: true });
        await go.waitFor();
        await shot(page, 'strict');
        const [tab] = await Promise.all([page.waitForEvent('popup'), go.click()]);
        await says(tab, tab.locator('#status'), /^Added “Made-up Story/);
        check(true, "a site whose CSP forbids that imports through the link's tab");
      })(),
      (async () => {
        const page = await start(CANCELLED);
        await says(page, page.box, /^Fetching page 1 of 2/);
        await page.box.getByText('Cancel', { exact: true }).click();
        check(await page.box.count() === 0, 'Cancel closes the box');
      })(),
      (async () => {
        const page = await start(BAD_KEY);
        await says(page, page.box, /bookmark is out of date/);
        check(true, 'an unknown key is turned away');
      })(),
    ]);
    const titles = await library.evaluate(() => fetch('/books/api/library').then(r => r.json()).then(b => b.map(x => x.title).sort()));
    check(titles.join() === [DIRECT, STRICT].map(id => `Made-up Story ${id}`).join(), 'the library has those two stories, not the cancelled one');
    code = 0;
  } catch (e) {
    console.log('FAILED: ' + e.message);
  } finally {
    if (browser) await browser.close();
    if (server) server.kill();
    fs.rmSync(data, { recursive: true, force: true });
  }
  process.exit(code);
})();
