import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { readFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { DEFAULT_DATA_DIR, deriveSchema, validateCampaign, type Campaign } from '../src/model.js';
import { Store } from '../src/store.js';
import { Screenshotter, mediaCommand } from '../src/render.js';
import { allowPrivateWebsites, campaignFixture, requireEnv, testDir } from './helpers.js';
allowPrivateWebsites();

const WEBSITE = 'https://muster-studio.example/';
const MAPS = 'https://maps.google.com/?cid=123';

function fallbackCampaign(): Campaign {
  return campaignFixture({ id: 'm1c-fallback',
    pages: [{ type: 'website', start: 0, end: 12, variable: 'maps_url', fallbackVariable: 'website', label: 'Page 1: Company Website' }] });
}

function setup(t: any) {
  mkdirSync(join(DEFAULT_DATA_DIR, 'tests'), { recursive: true });
  const dataDir = mkdtempSync(join(DEFAULT_DATA_DIR, 'tests', 'm1c-'));
  const store = new Store({ dataDir, publicBaseUrl: 'http://localhost:4321' });
  t.after(() => { store.close(); rmSync(dataDir, { recursive: true, force: true }); });
  store.campaignPut(fallbackCampaign(), 12);
  return store;
}

const urlValidator = { type: 'url', domain: null };

test('fallback schema: the section variable is optional, the fallback variable is required', () => {
  const campaign = fallbackCampaign();
  validateCampaign(campaign, 12);
  assert.deepEqual(deriveSchema(campaign), {
    maps_url: { label: 'Page 1: Company Website', required: false, validator: urlValidator },
    website: { label: 'Page 1: Company Website', required: true, validator: urlValidator },
  });
});

test('fallback validation rejects empty, self and prototype names', () => {
  validateCampaign(fallbackCampaign(), 12);
  for (const fallbackVariable of ['', 'maps_url', '__proto__', 'constructor', 'prototype', 42, null]) {
    const bad = structuredClone(fallbackCampaign());
    (bad.pages[0] as any).fallbackVariable = fallbackVariable;
    assert.throws(() => validateCampaign(bad, 12), `fallbackVariable ${String(fallbackVariable)}`);
  }
});

test('the stricter requirement wins when the fallback is another section variable', () => {
  const campaign = campaignFixture({ id: 'm1c-strict', pages: [
    { type: 'website', start: 0, end: 6, variable: 'maps_url', fallbackVariable: 'website' },
    { type: 'website', start: 6, end: 12, variable: 'website', fallbackVariable: 'other' },
  ] });
  validateCampaign(campaign, 12);
  const schema = deriveSchema(campaign);
  assert.equal(schema.maps_url.required, false);
  assert.equal(schema.website.required, true);
  assert.equal(schema.other.required, true);
});

test('import rows without maps_url render the website instead', t => {
  const store = setup(t);
  const response = store.importVideos('m1c-fallback', { videos: [
    { website: WEBSITE, originalUid: 'missing' },
    { website: WEBSITE, maps_url: '', originalUid: 'empty' },
    { website: WEBSITE, maps_url: '   ', originalUid: 'blank' },
  ], importId: 'fallback-rows', queueAllVideosForRender: true });
  assert.equal(response.invalidRows, 0);
  assert.equal(response.variableIssues, null);
  assert.equal(response.inserted, 3);
  const jobs = store.claim(3);
  assert.equal(jobs.length, 3);
  for (const job of jobs) assert.equal(job.variables.maps_url, WEBSITE, job.originalUid);
});

test('import keeps a present maps_url', t => {
  const store = setup(t);
  store.importVideos('m1c-fallback', { videos: [{ website: WEBSITE, maps_url: MAPS, originalUid: 'kept' }], importId: 'kept', queueAllVideosForRender: true });
  assert.equal(store.claim(1)[0].variables.maps_url, MAPS);
});

test('import without website and maps_url fails with website is required', t => {
  const store = setup(t);
  const response = store.importVideos('m1c-fallback', { videos: [{ originalUid: 'none' }], importId: 'missing-both' });
  assert.equal(response.invalidRows, 1);
  assert.deepEqual(response.variableIssues, { website: { affectedRows: [{ index: 0, value: '', errors: ['website is required'] }] } });
});

test('a present but invalid maps_url stays a URL error', t => {
  const store = setup(t);
  const response = store.importVideos('m1c-fallback', { videos: [{ website: WEBSITE, maps_url: 'not-a-url', originalUid: 'bad' }], importId: 'bad-maps' });
  assert.equal(response.invalidRows, 1);
  assert.deepEqual(response.variableIssues, { maps_url: { affectedRows: [{ index: 0, value: 'not-a-url', errors: ['Invalid URL for maps_url'] }] } });
});

test('campaigns without fallbackVariable keep schema and behavior', t => {
  const campaign = campaignFixture();
  validateCampaign(campaign, 12);
  assert.deepEqual(deriveSchema(campaign), {
    website_0: { label: 'Page 1: Company Website', required: true, validator: urlValidator },
    website_4: { label: 'Page 5: Company Website', required: true, validator: urlValidator },
  });
});

async function sampleGray(file: string, x: number, y: number, output: string): Promise<number> {
  await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-i', file, '-vf', `format=gray,crop=1:1:${x}:${y}`, '-frames:v', '1', '-update', '1', output]);
  const bytes = await readFile(output);
  return bytes[bytes.indexOf(Buffer.from('\n255\n')) + 5];
}

test('a parked pointer captures no hover tooltip', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  const dir = testDir('mouse-parking');
  const server = createServer((_request, response) => {
    response.setHeader('content-type', 'text/html');
    // The headless default pointer hovers nothing, so the tooltip starts visible and only parking hides it.
    response.end(`<!doctype html><style>
      body{margin:0;background:#fff;color:#000}
      #park{position:absolute;left:1700px;top:900px;width:220px;height:180px}
      #tip{position:absolute;left:500px;top:500px;width:200px;height:200px;background:#000}
      #park:hover~#tip{display:none}
    </style><h1>Muster Studio</h1><div id="park"></div><div id="tip"></div><div style="position:absolute;left:1400px;top:200px;width:400px;height:200px;background:#888"></div>`);
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const screenshotter = new Screenshotter(dir, 1, 120_000);
  try {
    const capture = await screenshotter.capture(`http://127.0.0.1:${(server.address() as { port: number }).port}`, join(dir, 'page.png'));
    assert.ok(await sampleGray(capture.path, 600, 600, join(dir, 'tip.pgm')) > 245, 'the hover tooltip is not visible in the capture');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});
