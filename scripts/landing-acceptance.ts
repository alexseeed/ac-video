import assert from 'node:assert/strict';
import { mkdir, readFile, readdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { chromium } from 'playwright';
import { createApp } from '../src/server.js';
import { DEFAULT_DATA_DIR } from '../src/model.js';
import { chromiumExecutable } from '../src/render.js';
import { campaignFixture } from '../test/helpers.js';

const outputDir = path.join(DEFAULT_DATA_DIR, 'landing-acceptance');
await mkdir(path.join(outputDir, 'tmp'), { recursive: true });
process.env.TMPDIR = path.join(outputDir, 'tmp');
const options = { dataDir: path.join(outputDir, 'db-' + Date.now()), publicBaseUrl: 'http://127.0.0.1', apiKeys: ['offline-api'], workerToken: 'offline-worker', internalViewToken: 'offline-internal', dispatch: false };
const app = createApp(options);
await new Promise<void>(done => app.server.listen(0, '127.0.0.1', done));
options.publicBaseUrl += ':' + (app.server.address() as any).port;
const campaign = campaignFixture(); app.store.campaignPut(campaign, 12);
const video = app.store.upsertVideo(campaign.id, { variables: { website_0: 'http://127.0.0.1', website_4: 'http://127.0.0.1', first_name: 'Alex', company_name: 'Beispiel GmbH', email: 'alex@example.invalid' } });
const job = app.store.claim(1)[0]; app.store.complete(job.id, { muxAssetId: 'offline-asset', playbackId: 'offline-playback', durationSec: 12, leaseToken: job.leaseToken });
const renderDirs = (await readdir(path.join(DEFAULT_DATA_DIR, 'render-tests'))).filter(s => s.startsWith('render-acceptance-')).sort();
const poster = await readFile(path.join(DEFAULT_DATA_DIR, 'render-tests', renderDirs.at(-1)!, 'segment-1.png'));
const browser = await chromium.launch({ headless: true, executablePath: await chromiumExecutable(), artifactsDir: process.env.TMPDIR, downloadsPath: process.env.TMPDIR, env: { ...process.env, TMPDIR: process.env.TMPDIR } });
const screenshots: string[] = [];
try {
  for (const [name, width, height] of [['desktop', 1440, 1000], ['mobile', 390, 844]] as const) {
    const context = await browser.newContext({ viewport: { width, height }, userAgent: 'Mozilla/5.0 OfflineAcceptance', serviceWorkers: 'block' });
    // Offline fake player supplies a native keyboard-accessible control surface; real Mux is never contacted.
    await context.route('**/*', async route => {
      const url = route.request().url();
      if (url.startsWith(options.publicBaseUrl)) return route.continue();
      if (url.startsWith('https://image.mux.com/')) return route.fulfill({ contentType: 'image/png', body: poster });
      if (url.startsWith('https://cdn.jsdelivr.net/')) return route.fulfill({ contentType: 'application/javascript', body: `customElements.define('mux-player',class extends HTMLElement{connectedCallback(){const root=this.attachShadow({mode:'open'});root.innerHTML='<style>video{width:100%;height:100%;display:block}</style><video controls aria-label="Offline Testvideo"></video>';root.querySelector('video').poster=this.getAttribute('poster');}});` });
      return route.abort('blockedbyclient');
    });
    const page = await context.newPage();
    await page.goto(options.publicBaseUrl + `/video/${video.shortId}`, { waitUntil: 'networkidle' });
    assert.equal(await page.locator('h1').textContent(), 'Video für Alex');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    await page.getByRole('link', { name: 'Termin buchen' }).focus(); assert.equal(await page.evaluate(() => document.activeElement?.textContent), 'Termin buchen');
    const image = path.join(outputDir, `${name}.png`); await page.screenshot({ path: image, fullPage: true }); screenshots.push(image);
    await context.close();
  }
  const events = app.store.db.prepare("SELECT trigger,count(*) count FROM events GROUP BY trigger").all();
  assert.equal((events.find((row: any) => row.trigger === 'VIDEO_VIEWED') as any)?.count, 2);
  assert.equal((events.find((row: any) => row.trigger === 'VIDEO_FIRST_VIEWED') as any)?.count, 1);
  await writeFile(path.join(outputDir, 'report.json'), JSON.stringify({ screenshots, viewportChecks: [1440, 390], fakeMuxPlayer: true, externalNetwork: false, events }, null, 2));
  console.log(JSON.stringify({ screenshots, status: 'PASS', fakeMuxPlayer: true }));
} finally { await browser.close(); await app.close(); }
