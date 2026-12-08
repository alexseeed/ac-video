import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, rm } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Screenshotter, mediaCommand } from '../src/render.js';
import { allowPrivateWebsites, requireEnv, testDir } from './helpers.js';
allowPrivateWebsites();

const overlayDir = path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures', 'overlays');

async function grayPixels(file: string, points: [number, number][], output: string): Promise<number[]> {
  const [[x, y]] = points;
  const graph = points.length === 1 ? `[0:v]format=gray,crop=1:1:${x}:${y}[pixels]` : [`[0:v]format=gray,split=${points.length}${points.map((_point, index) => `[p${index}]`).join('')}`,
    ...points.map(([px, py], index) => `[p${index}]crop=1:1:${px}:${py}[s${index}]`),
    `${points.map((_point, index) => `[s${index}]`).join('')}hstack=inputs=${points.length}[pixels]`].join(';');
  await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-i', file, '-filter_complex', graph, '-map', '[pixels]', '-frames:v', '1', '-update', '1', output]);
  const bytes = await readFile(output), pixels = bytes.subarray(bytes.indexOf(Buffer.from('\n255\n')) + 5);
  assert.equal(pixels.length, points.length);
  return [...pixels];
}

// Fixtures ping /__ping on overlay insertion; the ping must arrive before capture() returns,
// otherwise the test would pass vacuously without any overlay on the page.
const cases: { fixture: string; dark: [number, number][]; light: [number, number][] }[] = [
  { fixture: 'klaviyo.html', dark: [[950, 550]], light: [[100, 900]] },
  { fixture: 'shopify-privacy.html', dark: [[550, 550]], light: [[960, 950]] },
  { fixture: 'cookie-bars.html', dark: [[550, 550]], light: [[960, 940], [960, 1040], [180, 810]] },
  { fixture: 'shopify-chat.html', dark: [[550, 550]], light: [[1840, 940]] },
  { fixture: 'modal-backdrop.html', dark: [[950, 550]], light: [[100, 900], [750, 450]] },
  { fixture: 'present-from-load.html', dark: [[550, 550]], light: [[100, 900]] },
  { fixture: 'shadow-consent.html', dark: [[550, 550]], light: [[960, 540]] },
  { fixture: 'shadow-consent-generic.html', dark: [[550, 550]], light: [[960, 540]] },
  { fixture: 'tooltip-hints.html', dark: [[550, 550]], light: [[960, 520], [960, 620], [960, 720]] },
];

for (const { fixture, dark, light } of cases) {
  test(`shop overlay hidden, header and content visible: ${fixture}`, async t => {
    if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
    const dir = testDir('overlay');
    const pings = new Map<string, number>();
    const server = createServer(async (request, response) => {
      const url = request.url ?? '/';
      if (url.startsWith('/__ping?')) {
        pings.set(new URL(url, 'http://localhost').searchParams.get('name') ?? '?', Date.now());
        response.end('ok');
        return;
      }
      {
        const slow = /^\/slow-(\d+)$/.exec(url);
        if (slow) {
          setTimeout(() => response.end('ok'), Number(slow[1]));
          return;
        }
      }
      try {
        response.setHeader('content-type', 'text/html');
        response.end(await readFile(path.join(overlayDir, path.basename(url.split('?')[0])), 'utf8'));
      } catch { response.statusCode = 404; response.end('missing'); }
    });
    await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`http://127.0.0.1:${(server.address() as { port: number }).port}/${fixture}`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`${fixture} capture took ${elapsed} ms`);
      const pinged = pings.get(fixture);
      assert.ok(pinged && pinged < started + elapsed, 'overlay was inserted before the capture finished');
      assert.equal(capture.headerHeight, 80);
      assert.ok(capture.headerPath);
      const header = await grayPixels(capture.headerPath!, [[50, 20]], path.join(dir, 'header.pgm'));
      assert.ok(header[0] < 60, 'separate header capture contains the blue header');
      const pixels = await grayPixels(capture.path, [...dark, ...light], path.join(dir, 'page.pgm'));
      pixels.slice(0, dark.length).forEach((value, index) => assert.ok(value < 10, `content tile ${dark[index]} stays visible (${value})`));
      pixels.slice(dark.length).forEach((value, index) => assert.ok(value > 245, `overlay zone ${light[index]} shows page background (${value})`));
    } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
  });
}
