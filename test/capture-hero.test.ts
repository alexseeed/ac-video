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

test('hero dark veil: contentless black dim layer stays off, hero image shows', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('hero-dark-veil');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/dark-veil-hero.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`dark veil capture took ${elapsed} ms`);
      assert.ok(pings.get('dark-veil-hero.html'), 'page was rendered before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[480, 590], [1440, 590], [100, 1400]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] > 100, `hero image gray half shows through (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `hero image white half shows through (${pixels[1]})`);
      assert.ok(pixels[2] > 245, `below-fold background stays clean (${pixels[2]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});
