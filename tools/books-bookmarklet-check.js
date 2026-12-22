// The "Import to Library" bookmarklet (grab in app/static/books/library.js), run on a made-up Royal
// Road page in a real browser with its popup blocker on. Nothing is fetched from Royal Road.
//
//     node tools/books-bookmarklet-check.js --serve    (tools/check-all.sh does this)
//     ... --shots <folder>                              also saves a screenshot of the button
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

    const ctx = await browser.newContext({ viewport: { width: 390, height: 700 } });
    ctx.setDefaultTimeout(8000);
    await ctx.addCookies([{ name: 'books_user', value: 'checker', url: base }]);
    const library = await ctx.newPage();
    await library.goto(base + '/books');
    const bookmarklet = decodeURIComponent((await library.locator('#bookmarklet').getAttribute('href')).replace(/^javascript:/, ''));

    let onLoad = false; // whether the page runs the bookmarklet itself, which no click stands behind
    await ctx.route(SITE + '/**', route => {
      const p = new URL(route.request().url()).pathname;
      const body = p.includes('/chapter/') ? chapter : story(p.split('/')[2], onLoad && bookmarklet);
      return route.fulfill({ contentType: 'text/html', body });
    });
    const done = popup => popup.getByText(/^Added “Made-up Story/).waitFor().catch(async () => {
      throw new Error(`the popup at ${popup.url()} says: ${await popup.locator('body').innerText()}`);
    });
    const page = await ctx.newPage();

    // Allowed: evaluate counts as a click.
    await page.goto(SITE + storyPath(101));
    let [popup] = await Promise.all([page.waitForEvent('popup'), page.evaluate(bookmarklet)]);
    await done(popup);
    check(await page.locator('#import-to-library').count() === 0, 'popup allowed: imports with no button');
    await popup.close();

    // Blocked: the button appears, and clicking it imports.
    onLoad = true;
    let popups = 0;
    page.on('popup', () => popups++);
    await page.goto(SITE + storyPath(102));
    const button = page.locator('#import-to-library button', { hasText: 'Import to Library' });
    await button.waitFor();
    check(popups === 0, 'popup blocked: the page gets a button instead');
    if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'bookmarklet-button.png') });
    [popup] = await Promise.all([page.waitForEvent('popup'), button.click()]);
    await done(popup);
    check(await page.locator('#import-to-library').count() === 0, 'clicking it imports the story, and the button goes');

    const books = await library.evaluate(() => fetch('/books/api/library').then(r => r.json()));
    check(books.length === 2, 'both stories are in the library');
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
