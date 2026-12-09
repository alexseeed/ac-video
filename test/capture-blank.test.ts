import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, rm } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Screenshotter, mediaCommand } from '../src/render.js';
import { allowPrivateWebsites, requireEnv, testDir } from './helpers.js';
allowPrivateWebsites();

const captureDir = path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures', 'capture');

async function grayPixels(file: string, points: [number, number][], output: string): Promise<number[]> {
  const graph = points.length === 1 ? `[0:v]format=gray,crop=1:1:${points[0][0]}:${points[0][1]}[pixels]` : [`[0:v]format=gray,split=${points.length}${points.map((_point, index) => `[p${index}]`).join('')}`,
    ...points.map(([px, py], index) => `[p${index}]crop=1:1:${px}:${py}[s${index}]`),
    `${points.map((_point, index) => `[s${index}]`).join('')}hstack=inputs=${points.length}[pixels]`].join(';');
  await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-i', file, '-filter_complex', graph, '-map', '[pixels]', '-frames:v', '1', '-update', '1', output]);
  const bytes = await readFile(output), pixels = bytes.subarray(bytes.indexOf(Buffer.from('\n255\n')) + 5);
  assert.equal(pixels.length, points.length);
  return [...pixels];
}

async function withServer(run: (base: string, pings: Map<string, number>) => Promise<void>): Promise<void> {
  const pings = new Map<string, number>();
  const server = createServer(async (request, response) => {
    const url = request.url ?? '/';
    if (url.startsWith('/__ping?')) {
      pings.set(new URL(url, 'http://localhost').searchParams.get('name') ?? '?', Date.now());
      response.end('ok');
      return;
    }
    try {
      response.setHeader('content-type', 'text/html');
      response.end(await readFile(path.join(captureDir, path.basename(url.split('?')[0])), 'utf8'));
    } catch { response.statusCode = 404; response.end('missing'); }
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    await run(`http://127.0.0.1:${(server.address() as { port: number }).port}`, pings);
  } finally {
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
}

test('blank scroll-lock: fixed body keeps content visible, modal stays hidden', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('blank-scroll-lock');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/scroll-lock-body.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`scroll-lock capture took ${elapsed} ms`);
      assert.ok(pings.get('scroll-lock-body.html'), 'page was rendered before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900], [750, 450]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `content tile stays visible (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `veil zone shows page background (${pixels[1]})`);
      assert.ok(pixels[2] > 245, `card zone shows page background (${pixels[2]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('blank fade-in: stylesheet body opacity keeps the painted page visible', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('blank-fadein');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/fadein-body.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`fade-in capture took ${elapsed} ms`);
      assert.ok(pings.get('fadein-body.html'), 'fade-in script ran before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900], [960, 1040]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `content tile stays visible (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
      assert.ok(pixels[2] > 245, `banner zone shows page background (${pixels[2]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('blank fixed hero: fullscreen parallax hero stays visible, cookie bar hidden', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('blank-fixed-hero');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/fixed-hero.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`fixed hero capture took ${elapsed} ms`);
      assert.ok(pings.get('fixed-hero.html'), 'page was rendered before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[200, 500], [960, 1040], [950, 1500], [100, 1400]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `hero stays visible (${pixels[0]})`);
      assert.ok(pixels[1] < 200, `cookie bar zone shows the hero band, not the white bar (${pixels[1]})`);
      assert.ok(pixels[2] < 10, `below-fold tile stays visible (${pixels[2]})`);
      assert.ok(pixels[3] > 245, `below-fold background stays clean (${pixels[3]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});
