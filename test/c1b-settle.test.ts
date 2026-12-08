import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, rm } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { RenderError, Screenshotter, mediaCommand } from '../src/render.js';
import { allowPrivateWebsites, requireEnv, testDir } from './helpers.js';
allowPrivateWebsites();

const overlayDir = path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures', 'overlays');
const BLACK_PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAACXBIWXMAAAABAAAAAQBPJcTWAAAADElEQVR4nGNkYGAAAAAIAAI76MGHAAAAAElFTkSuQmCC', 'base64');

async function grayPixels(file: string, points: [number, number][], output: string): Promise<number[]> {
  const graph = points.length === 1 ? `[0:v]format=gray,crop=1:1:${points[0][0]}:${points[0][1]}[pixels]` : [`[0:v]format=gray,split=${points.length}${points.map((_point, index) => `[p${index}]`).join('')}`,
    ...points.map(([px, py], index) => `[p${index}]crop=1:1:${px}:${py}[s${index}]`),
    `${points.map((_point, index) => `[s${index}]`).join('')}hstack=inputs=${points.length}[pixels]`].join(';');
  await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-i', file, '-filter_complex', graph, '-map', '[pixels]', '-frames:v', '1', '-update', '1', output]);
  const bytes = await readFile(output), pixels = bytes.subarray(bytes.indexOf(Buffer.from('\n255\n')) + 5);
  assert.equal(pixels.length, points.length);
  return [...pixels];
}

async function withServer(t: { diagnostic(msg: string): void }, run: (base: string, pings: Map<string, number>) => Promise<void>): Promise<void> {
  const pings = new Map<string, number>();
  const server = createServer(async (request, response) => {
    const url = request.url ?? '/';
    if (url.startsWith('/__ping?')) {
      pings.set(new URL(url, 'http://localhost').searchParams.get('name') ?? '?', Date.now());
      response.end('ok');
      return;
    }
    const slowPng = /^\/png-slow-(\d+)$/.exec(url);
    if (slowPng) {
      setTimeout(() => { response.setHeader('content-type', 'image/png'); response.end(BLACK_PNG); }, Number(slowPng[1]));
      return;
    }
    if (url === '/empty-comment-b.css') {
      response.setHeader('content-type', 'text/css');
      response.end('/* Kommentar ohne Regeln (leeres Child-Thema, Fall 650p) */\n');
      return;
    }
    if (url === '/theme-ok-b.css') {
      response.setHeader('content-type', 'text/css');
      response.end('body{margin:0;height:1500px;background:#fff;color:#000;font-family:sans-serif}.banner{height:400px;background:#000;color:#fff}main{padding:100px 20px}\n');
      return;
    }
    if (url === '/side-ok-b.css') {
      response.setHeader('content-type', 'text/css');
      response.end('main{line-height:1.5}.deco{color:#333}\n');
      return;
    }
    if (url === '/wrongtype-b.css') {
      response.setHeader('content-type', 'text/html');
      response.end('<!doctype html><title>Fehler</title><p>Nicht gefunden</p>\n');
      return;
    }
    try {
      response.setHeader('content-type', 'text/html');
      response.end(await readFile(path.join(overlayDir, path.basename(url.split('?')[0])), 'utf8'));
    } catch { response.statusCode = 404; response.end('missing'); }
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    await run(`http://127.0.0.1:${(server.address() as { port: number }).port}`, pings);
  } finally {
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
}

test('C1: late hero image is captured', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(t, async (base, pings) => {
    const dir = testDir('c1b-hero');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/late-hero-b.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`late hero capture took ${elapsed} ms`);
      const pinged = pings.get('late-hero-b.html');
      assert.ok(pinged && pinged < started + elapsed, 'hero image arrived before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `late hero paints (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1: near-zero reveal opacity is shown', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(t, async (base, pings) => {
    const dir = testDir('c1b-faint');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/faint-hero-b.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`faint hero capture took ${elapsed} ms`);
      const pinged = pings.get('faint-hero-b.html');
      assert.ok(pinged && pinged < started + elapsed, 'page was rendered before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `faint hero reveals (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1: slider finishes before the animation freeze', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(t, async (base, pings) => {
    const dir = testDir('c1b-slide');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/slide-hero-b.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`slide hero capture took ${elapsed} ms`);
      const pinged = pings.get('slide-hero-b.html');
      assert.ok(pinged && pinged < started + elapsed, 'slide finished before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `settled slide paints (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1: late-activating slide is revealed after the settle', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(t, async (base, pings) => {
    const dir = testDir('c1b-aria');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/late-aria-b.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`late aria capture took ${elapsed} ms`);
      const pinged = pings.get('late-aria-b.html');
      assert.ok(pinged && pinged < started + elapsed, 'slide activated before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 800]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `late slide reveals (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1: slider carrier resets, centered content keeps its transform', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(t, async (base, pings) => {
    const dir = testDir('c1b-carrier');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/carrier-b.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`carrier capture took ${elapsed} ms`);
      const pinged = pings.get('carrier-b.html');
      assert.ok(pinged && pinged < started + elapsed, 'page was rendered before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[50, 550], [900, 550], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `carrier resets onscreen (${pixels[0]})`);
      assert.ok(pixels[1] < 10, `centered content keeps transform (${pixels[1]})`);
      assert.ok(pixels[2] > 245, `background stays clean (${pixels[2]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1: contentless overlay stays off, painted content shows', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(t, async (base, pings) => {
    const dir = testDir('c1b-veil');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/veil-b.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`veil capture took ${elapsed} ms`);
      const pinged = pings.get('veil-b.html');
      assert.ok(pinged && pinged < started + elapsed, 'page was rendered before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `painted tile shows through (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1: fixed parallax hero shows, body-level fixed image hides', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(t, async (base, pings) => {
    const dir = testDir('c1b-fixedhero');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/fixed-hero-b.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`fixed hero capture took ${elapsed} ms`);
      const pinged = pings.get('fixed-hero-b.html');
      assert.ok(pinged && pinged < started + elapsed, 'page was rendered before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [150, 850], [100, 950]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `parallax hero shows (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `body-level overlay still hides (${pixels[1]})`);
      assert.ok(pixels[2] > 245, `background stays clean (${pixels[2]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1: comment-only stylesheet captures fine, no empty failure', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(t, async base => {
    const dir = testDir('c1b-emptycss');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/empty-css-b.html`, path.join(dir, 'page.png'));
      t.diagnostic(`empty-css capture took ${Date.now() - started} ms`);
      const pixels = await grayPixels(capture.path, [[950, 200], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `banner paints (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1: styled page with an extra 404 stylesheet still captures', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(t, async base => {
    const dir = testDir('c1b-extra404');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/styled-extra-404-b.html`, path.join(dir, 'page.png'));
      t.diagnostic(`extra-404 capture took ${Date.now() - started} ms`);
      const pixels = await grayPixels(capture.path, [[950, 200], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `banner paints (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1: styled page with an HTML error page as stylesheet still captures', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(t, async base => {
    const dir = testDir('c1b-wrongtype');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/styled-wrongtype-b.html`, path.join(dir, 'page.png'));
      t.diagnostic(`wrongtype capture took ${Date.now() - started} ms`);
      const pixels = await grayPixels(capture.path, [[950, 200], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `banner paints (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1: missing theme stylesheet fails for retry, no unstyled video', async t => {
  if (!requireEnv(t, 'chromium')) return;
  await withServer(t, async base => {
    const dir = testDir('c1b-unstyled');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      await assert.rejects(screenshotter.capture(`${base}/unstyled-b.html`, path.join(dir, 'page.png')), (error: unknown) => {
        assert.ok(error instanceof RenderError);
        assert.equal(error.reason, 'website_unreachable');
        assert.equal(error.detail, 'stylesheet_empty');
        return true;
      });
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});
