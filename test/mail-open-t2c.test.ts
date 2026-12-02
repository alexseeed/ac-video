import { test } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { createApp } from '../src/server.js';
import { isBot, sign } from '../src/landing.js';
import { randomId } from '../src/model.js';
import { campaignFixture, testDir } from './helpers.js';

const apiKey = 'mail-open-t2c-fixture-api';
const workerToken = 'mail-open-t2c-fixture-worker';
const HUMAN_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) FixtureBrowser/1.0';
const OUTLOOK_UA = 'Microsoft Office/16.0 (Windows NT 10.0; Microsoft Outlook 16.0.17928; Pro)';
const SIGNAL_HOOK = 'https://signal.example/hook';
const CUSTOMER_HOOK = 'https://kunde.example/hook';

async function setup(t: any, opts: { now?: () => number } = {}) {
  const savedHosts = process.env.MAIL_OPEN_WEBHOOK_HOSTS;
  const savedIps = process.env.MAIL_OPEN_IGNORE_IPS;
  t.after(() => {
    if (savedHosts === undefined) delete process.env.MAIL_OPEN_WEBHOOK_HOSTS; else process.env.MAIL_OPEN_WEBHOOK_HOSTS = savedHosts;
    if (savedIps === undefined) delete process.env.MAIL_OPEN_IGNORE_IPS; else process.env.MAIL_OPEN_IGNORE_IPS = savedIps;
  });
  process.env.MAIL_OPEN_WEBHOOK_HOSTS = 'signal.example';
  delete process.env.MAIL_OPEN_IGNORE_IPS;
  const app = createApp({ dataDir: testDir('mail-open-t2c'), publicBaseUrl: 'http://localhost', apiKeys: [apiKey], workerToken, internalViewToken: 'mail-open-t2c-internal', previewSecret: 'mail-open-t2c-preview', dispatch: false, ...(opts.now ? { now: opts.now } : {}) });
  app.store.campaignPut(campaignFixture(), 12);
  await new Promise<void>(done => app.server.listen(0, '127.0.0.1', done));
  const address = app.server.address() as any;
  const base = `http://127.0.0.1:${address.port}`;
  t.after(() => app.close());
  const request = (path: string, init: RequestInit = {}) => new Promise<Response>((done, reject) => {
    const request = http.request(base + path, { method: init.method ?? 'GET', headers: { host: 'localhost', 'user-agent': HUMAN_UA, ...init.headers as any } }, async response => {
      const chunks: Buffer[] = []; for await (const chunk of response) chunks.push(chunk);
      done(new Response(response.statusCode === 204 ? null : Buffer.concat(chunks), { status: response.statusCode, headers: response.headers as any }));
    }); request.on('error', reject); request.end(init.body ?? undefined);
  });
  const ready = (email = `mail-open-t2c-${Math.random().toString(36).slice(2)}@example.invalid`) => {
    const video = app.store.upsertVideo(campaignFixture().id, { variables: { website_0: 'http://localhost', website_4: 'http://localhost', email } });
    const job = app.store.claim(1)[0]; app.store.complete(job.id, { muxAssetId: 'asset-mail-open', playbackId: 'playback-mail-open', videoFileUrl: 'https://stream.mux.com/playback-mail-open/highest.mp4', backgroundRecordedAt: '2026-10-15T00:00:00.000Z', durationSec: 12, leaseToken: job.leaseToken });
    return video;
  };
  const events = (videoId: string, trigger: string) => app.store.db.prepare('SELECT * FROM events WHERE video_id=? AND trigger=? ORDER BY event_at,rowid').all(videoId, trigger) as any[];
  const outboxFor = (eventId: string) => app.store.db.prepare('SELECT * FROM outbox WHERE event_id=? ORDER BY target_url').all(eventId) as any[];
  const capture = (method: 'log' | 'error') => {
    const lines: string[] = []; const original = console[method];
    console[method] = ((...args: any[]) => { lines.push(args.map(String).join(' ')); }) as any;
    t.after(() => { console[method] = original; });
    return lines;
  };
  return { ...app, request, ready, events, outboxFor, capture };
}

test('t2c: mail_open hat session mail_open und zählt nicht als Start', async t => {
  const app = await setup(t);
  const video = app.ready();
  assert.equal((await app.request(`/thumbnail/${video.shortId}.gif`)).status, 302);
  const started = app.events(video.id, 'VIDEO_STARTED');
  assert.equal(started.length, 1);
  assert.equal(started[0].session, 'mail_open');
  assert.equal(JSON.parse(started[0].payload).source, 'mail_open');
  const campaignId = campaignFixture().id;
  assert.equal(app.store.platformVideos(campaignId).videos[0].stats.starts, 0);
  const stats = app.store.platformStats(campaignId);
  assert.equal(stats.events.VIDEO_STARTED, 0);
  assert.equal(stats.uniqueVideos.started, 0);
  const list = app.store.platformVideo(campaignId, video.id).events;
  const entry = list.find((row: any) => row.trigger === 'VIDEO_STARTED')!;
  assert.deepEqual(entry, { trigger: 'VIDEO_STARTED', at: entry.at, source: 'mail_open' });
  assert.equal(app.store.track(video.shortId, 'STARTED', 'player-session').accepted, true);
  assert.equal(app.store.platformVideos(campaignId).videos[0].stats.starts, 1);
  const after = app.store.platformStats(campaignId);
  assert.equal(after.events.VIDEO_STARTED, 1);
  assert.equal(after.uniqueVideos.started, 1);
  const realEntry = app.store.platformVideo(campaignId, video.id).events.find((row: any) => row.trigger === 'VIDEO_STARTED' && !('source' in row))!;
  assert.deepEqual(Object.keys(realEntry).sort(), ['at', 'trigger']);
});

test('t2c: FIRST-Regel übersteht Payload-Cleanup', async t => {
  const app = await setup(t);
  app.store.webhookPut({ trigger: 'VIDEO_FIRST_STARTED', webhookUrl: SIGNAL_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_FIRST_STARTED', webhookUrl: CUSTOMER_HOOK });
  const video = app.ready();
  await app.request(`/thumbnail/${video.shortId}.gif`);
  app.store.db.prepare('UPDATE events SET payload=NULL WHERE video_id=?').run(video.id);
  assert.equal(app.store.track(video.shortId, 'STARTED', 'player-session').accepted, true);
  const firsts = app.events(video.id, 'VIDEO_FIRST_STARTED');
  assert.equal(firsts.length, 2);
  assert.deepEqual(app.outboxFor(firsts[1].id).map(row => row.target_url), [CUSTOMER_HOOK]);
});

test('t2c: trackMailOpen-Fehler bricht die Bildauslieferung nicht ab', async t => {
  const app = await setup(t);
  const errors = app.capture('error');
  const video = app.ready();
  app.store.trackMailOpen = (() => { throw Error('boom'); }) as any;
  const res = await app.request(`/thumbnail/${video.shortId}.gif`);
  assert.equal(res.status, 302);
  assert.equal(errors.length, 1);
  assert.match(errors[0], /mail_open/);
  assert.ok(!errors[0].includes(video.shortId));
});

test('t2c: echte Payloads an kunde.example sind mit und ohne mail_open byte-gleich', async t => {
  const now = 1_764_000_000_000;
  const app = await setup(t, { now: () => now });
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: SIGNAL_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: CUSTOMER_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_FIRST_STARTED', webhookUrl: SIGNAL_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_FIRST_STARTED', webhookUrl: CUSTOMER_HOOK });
  const vars = { website_0: 'http://localhost', website_4: 'http://localhost', email: 'same@example.invalid' };
  const mk = () => {
    const video = app.store.upsertVideo(campaignFixture().id, { variables: { ...vars } });
    const job = app.store.claim(1)[0]; app.store.complete(job.id, { muxAssetId: 'asset-mail-open', playbackId: 'playback-mail-open', videoFileUrl: 'https://stream.mux.com/playback-mail-open/highest.mp4', backgroundRecordedAt: '2026-10-15T00:00:00.000Z', durationSec: 12, leaseToken: job.leaseToken });
    return video;
  };
  const withMail = mk(); const withoutMail = mk();
  await app.request(`/thumbnail/${withMail.shortId}.gif`);
  assert.ok(!((app.store.video(withMail.id) as any).triggeredWebhooks ?? []).includes('VIDEO_FIRST_STARTED'));
  assert.equal(app.store.track(withMail.shortId, 'STARTED', 's-with').accepted, true);
  assert.equal(app.store.track(withoutMail.shortId, 'STARTED', 's-without').accepted, true);
  const customerPayload = (videoId: string, trigger: string) => (app.store.db.prepare(
    'SELECT e.payload FROM outbox o JOIN events e ON e.id=o.event_id WHERE e.video_id=? AND e.trigger=? AND o.target_url=? ORDER BY e.event_at,e.rowid').all(videoId, trigger, CUSTOMER_HOOK) as any[]).map(row => row.payload);
  const norm = (payload: string, video: { id: string; shortId: string }) => payload.split(video.id).join('<id>').split(video.shortId).join('<short>');
  for (const trigger of ['VIDEO_STARTED', 'VIDEO_FIRST_STARTED']) {
    const a = customerPayload(withMail.id, trigger); const b = customerPayload(withoutMail.id, trigger);
    assert.equal(a.length, 1); assert.equal(b.length, 1);
    assert.equal(norm(a[0], withMail), norm(b[0], withoutMail));
  }
});

test('t2c: Outlook-UA zählt auf der Thumbnail-Route, Scanner bleibt gesperrt', async t => {
  const app = await setup(t);
  const { isThumbnailBot } = await import('../src/landing.js') as any;
  assert.equal(isBot(OUTLOOK_UA), true);
  assert.equal(isThumbnailBot(OUTLOOK_UA), false);
  assert.equal(isThumbnailBot('SecurityScanner/2.0'), true);
  assert.equal(isThumbnailBot(`${OUTLOOK_UA} Scanner`), true);
  assert.equal(isThumbnailBot(''), true);
  const outlook = app.ready();
  assert.equal((await app.request(`/thumbnail/${outlook.shortId}.gif`, { headers: { 'user-agent': OUTLOOK_UA } })).status, 302);
  assert.equal(app.events(outlook.id, 'VIDEO_STARTED').length, 1);
  const scanner = app.ready();
  await app.request(`/thumbnail/${scanner.shortId}.gif`, { headers: { 'user-agent': 'SecurityScanner/2.0' } });
  assert.equal(app.events(scanner.id, 'VIDEO_STARTED').length, 0);
  const mixed = app.ready();
  await app.request(`/thumbnail/${mixed.shortId}.gif`, { headers: { 'user-agent': `${OUTLOOK_UA} Scanner` } });
  assert.equal(app.events(mixed.id, 'VIDEO_STARTED').length, 0);
});

test('t2c: Landingpage und Beacon behandeln Outlook weiter als Bot', async t => {
  const app = await setup(t);
  const video = app.ready();
  assert.equal((await app.request(`/video/${video.shortId}`, { headers: { 'user-agent': OUTLOOK_UA } })).status, 200);
  const sessionId = randomId();
  const session = `${sessionId}.${sign(sessionId, workerToken)}`;
  const expires = String(Date.now() + 60_000);
  const token = `${expires}.${sign(`${video.shortId}:${session}:${expires}`, workerToken)}`;
  const beacon = (ua: string) => app.request('/e', { method: 'POST', headers: { 'user-agent': ua, cookie: `ac_session=${session}`, 'content-type': 'application/json' }, body: JSON.stringify({ shortId: video.shortId, token, type: 'VIEWED' }) });
  assert.deepEqual(await (await beacon(OUTLOOK_UA)).json(), { accepted: false });
  assert.deepEqual(await (await beacon(HUMAN_UA)).json(), { accepted: true });
});

test('t2c: je mail_open genau eine Logzeile mit nur event und ua-Klasse', async t => {
  const app = await setup(t);
  const logs = app.capture('log');
  const video = app.ready();
  const gmailUa = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36 (via ggpht.com GoogleImageProxy)';
  await app.request(`/thumbnail/${video.shortId}.gif`, { headers: { 'user-agent': gmailUa } });
  assert.equal(logs.length, 1);
  assert.deepEqual(JSON.parse(logs[0]), { event: 'mail_open', ua: 'gmail-proxy' });
  await app.request(`/thumbnail/${video.shortId}.gif`, { headers: { 'user-agent': gmailUa } });
  assert.equal(logs.length, 1);
  const outlook = app.ready();
  await app.request(`/thumbnail/${outlook.shortId}.gif`, { headers: { 'user-agent': OUTLOOK_UA } });
  assert.deepEqual(JSON.parse(logs[1]), { event: 'mail_open', ua: 'outlook' });
  assert.ok(!logs.join('\n').includes(video.shortId) && !logs.join('\n').includes(outlook.shortId));
});
