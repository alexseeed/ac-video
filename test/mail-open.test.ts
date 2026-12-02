import { test } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { createApp } from '../src/server.js';
import { campaignFixture, testDir } from './helpers.js';

const apiKey = 'mail-open-fixture-api';
const workerToken = 'mail-open-fixture-worker';
const HUMAN_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) FixtureBrowser/1.0';
const SIGNAL_HOOK = 'https://signal.example/hook';
const CUSTOMER_HOOK = 'https://kunde.example/hook';

async function setup(t: any) {
  const savedHosts = process.env.MAIL_OPEN_WEBHOOK_HOSTS;
  const savedIps = process.env.MAIL_OPEN_IGNORE_IPS;
  t.after(() => {
    if (savedHosts === undefined) delete process.env.MAIL_OPEN_WEBHOOK_HOSTS; else process.env.MAIL_OPEN_WEBHOOK_HOSTS = savedHosts;
    if (savedIps === undefined) delete process.env.MAIL_OPEN_IGNORE_IPS; else process.env.MAIL_OPEN_IGNORE_IPS = savedIps;
  });
  process.env.MAIL_OPEN_WEBHOOK_HOSTS = 'signal.example';
  delete process.env.MAIL_OPEN_IGNORE_IPS;
  const app = createApp({ dataDir: testDir('mail-open'), publicBaseUrl: 'http://localhost', apiKeys: [apiKey], workerToken, internalViewToken: 'mail-open-internal', previewSecret: 'mail-open-preview', dispatch: false });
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
  const ready = () => {
    const video = app.store.upsertVideo(campaignFixture().id, { variables: { website_0: 'http://localhost', website_4: 'http://localhost', email: `mail-open-${Math.random().toString(36).slice(2)}@example.invalid` } });
    const job = app.store.claim(1)[0]; app.store.complete(job.id, { muxAssetId: 'asset-mail-open', playbackId: 'playback-mail-open', videoFileUrl: 'https://stream.mux.com/playback-mail-open/highest.mp4', backgroundRecordedAt: '2026-10-15T00:00:00.000Z', durationSec: 12, leaseToken: job.leaseToken });
    return video;
  };
  const events = (videoId: string, trigger: string) => app.store.db.prepare('SELECT * FROM events WHERE video_id=? AND trigger=? ORDER BY event_at,rowid').all(videoId, trigger) as any[];
  const outboxFor = (eventId: string) => app.store.db.prepare('SELECT * FROM outbox WHERE event_id=? ORDER BY target_url').all(eventId) as any[];
  return { ...app, request, ready, events, outboxFor };
}

test('mail open: first thumbnail GET stores STARTED with source mail_open for allowed hosts only', async t => {
  const app = await setup(t);
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: SIGNAL_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: CUSTOMER_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: 'https://mail.signal.example/hook' });
  app.store.webhookPut({ trigger: 'VIDEO_FIRST_STARTED', webhookUrl: SIGNAL_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_FIRST_STARTED', webhookUrl: CUSTOMER_HOOK });
  const video = app.ready();
  const before = app.store.payload(app.store.video(video.id), 'VIDEO_STARTED');
  const res = await app.request(`/thumbnail/${video.shortId}.gif`);
  assert.equal(res.status, 302);
  assert.equal(res.headers.get('location'), 'https://image.mux.com/playback-mail-open/animated.gif?start=0&end=5&width=448&fps=2');
  assert.equal(res.headers.get('cache-control'), 'public, max-age=3600');
  const started = app.events(video.id, 'VIDEO_STARTED');
  assert.equal(started.length, 1);
  const payload = JSON.parse(started[0].payload);
  assert.equal(payload.source, 'mail_open');
  assert.equal(payload.event, 'VIDEO_STARTED');
  assert.deepEqual(Object.keys(payload).sort(), [...Object.keys(before).sort(), 'source'].sort());
  const first = app.events(video.id, 'VIDEO_FIRST_STARTED');
  assert.equal(first.length, 1);
  assert.equal(JSON.parse(first[0].payload).source, 'mail_open');
  assert.equal(app.events(video.id, 'VIDEO_VIEWED').length, 0);
  assert.deepEqual(app.outboxFor(started[0].id).map(row => row.target_url), [SIGNAL_HOOK]);
  assert.deepEqual(app.outboxFor(first[0].id).map(row => row.target_url), [SIGNAL_HOOK]);
});

test('mail open: second thumbnail GET stores nothing and keeps PNG caching', async t => {
  const app = await setup(t);
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: SIGNAL_HOOK });
  const video = app.ready();
  await app.request(`/thumbnail/${video.shortId}.png`);
  const before = (app.store.db.prepare('SELECT count(*) n FROM events WHERE video_id=?').get(video.id) as any).n;
  const res = await app.request(`/thumbnail/${video.shortId}.png`);
  assert.equal(res.status, 302);
  assert.equal(res.headers.get('location'), 'https://image.mux.com/playback-mail-open/thumbnail.png?time=0&width=600');
  assert.equal(res.headers.get('cache-control'), 'public, max-age=31536000, immutable');
  assert.equal((app.store.db.prepare('SELECT count(*) n FROM events WHERE video_id=?').get(video.id) as any).n, before);
});

test('mail open: internal cookie, HEAD, bot UA, ignored IP and unfinished video store nothing', async t => {
  const app = await setup(t);
  process.env.MAIL_OPEN_IGNORE_IPS = '203.0.113.7, 198.51.100.9';
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: SIGNAL_HOOK });
  const video = app.ready();
  const count = () => (app.store.db.prepare("SELECT count(*) n FROM events WHERE video_id=? AND trigger='VIDEO_STARTED'").get(video.id) as any).n;
  assert.equal((await app.request(`/thumbnail/${video.shortId}.gif`, { method: 'HEAD' })).status, 302);
  assert.equal(count(), 0);
  await app.request(`/thumbnail/${video.shortId}.gif`, { headers: { 'user-agent': 'Googlebot' } });
  assert.equal(count(), 0);
  const redirect = await app.request(`/video/${video.shortId}?internal=mail-open-internal`);
  const internalCookie = redirect.headers.get('set-cookie')!.split(';')[0];
  await app.request(`/thumbnail/${video.shortId}.gif`, { headers: { cookie: internalCookie } });
  assert.equal(count(), 0);
  await app.request(`/thumbnail/${video.shortId}.gif`, { headers: { 'x-forwarded-for': '203.0.113.7' } });
  assert.equal(count(), 0);
  await app.request(`/thumbnail/${video.shortId}.gif`, { headers: { 'x-forwarded-for': '198.51.100.9, 70.41.3.18' } });
  assert.equal(count(), 0);
  await app.request(`/thumbnail/${video.shortId}.gif`, { headers: { 'x-real-ip': '203.0.113.7' } });
  assert.equal(count(), 0);
  const pending = app.store.upsertVideo(campaignFixture().id, { variables: { website_0: 'http://localhost', website_4: 'http://localhost', email: 'pending@example.invalid' }, queueForRender: false });
  assert.equal((await app.request(`/thumbnail/${pending.shortId}.gif`)).status, 404);
  assert.equal((app.store.db.prepare("SELECT count(*) n FROM events WHERE video_id=? AND trigger='VIDEO_STARTED'").get(pending.id) as any).n, 0);
  await app.request(`/thumbnail/${video.shortId}.gif`, { headers: { 'x-forwarded-for': '198.51.100.7' } });
  assert.equal(count(), 1);
});

test('mail open: existing real STARTED blocks thumbnail tracking and carries no source', async t => {
  const app = await setup(t);
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: SIGNAL_HOOK });
  const video = app.ready();
  assert.equal(app.store.track(video.shortId, 'STARTED', 'real-session').accepted, true);
  const before = (app.store.db.prepare('SELECT count(*) n FROM events WHERE video_id=?').get(video.id) as any).n;
  assert.equal((await app.request(`/thumbnail/${video.shortId}.jpg`)).status, 302);
  assert.equal((app.store.db.prepare('SELECT count(*) n FROM events WHERE video_id=?').get(video.id) as any).n, before);
  const started = app.events(video.id, 'VIDEO_STARTED');
  assert.equal(started.length, 1);
  assert.equal('source' in JSON.parse(started[0].payload), false);
});

test('mail open: real STARTED after mail_open reaches all hooks, FIRST only the remaining', async t => {
  const app = await setup(t);
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: SIGNAL_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: CUSTOMER_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_FIRST_STARTED', webhookUrl: SIGNAL_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_FIRST_STARTED', webhookUrl: CUSTOMER_HOOK });
  const video = app.ready();
  await app.request(`/thumbnail/${video.shortId}.gif`);
  assert.equal(app.store.track(video.shortId, 'STARTED', 'player-session').accepted, true);
  const started = app.events(video.id, 'VIDEO_STARTED');
  assert.equal(started.length, 2);
  assert.equal(JSON.parse(started[0].payload).source, 'mail_open');
  assert.equal('source' in JSON.parse(started[1].payload), false);
  assert.deepEqual(app.outboxFor(started[1].id).map(row => row.target_url).sort(), [CUSTOMER_HOOK, SIGNAL_HOOK].sort());
  const firsts = app.events(video.id, 'VIDEO_FIRST_STARTED');
  assert.equal(firsts.length, 2);
  assert.equal(JSON.parse(firsts[0].payload).source, 'mail_open');
  assert.equal('source' in JSON.parse(firsts[1].payload), false);
  assert.deepEqual(app.outboxFor(firsts[0].id).map(row => row.target_url), [SIGNAL_HOOK]);
  assert.deepEqual(app.outboxFor(firsts[1].id).map(row => row.target_url), [CUSTOMER_HOOK]);
  assert.equal(app.store.track(video.shortId, 'STARTED', 'player-session-2').accepted, true);
  assert.equal(app.events(video.id, 'VIDEO_FIRST_STARTED').length, 2);
  assert.equal(app.events(video.id, 'VIDEO_STARTED').length, 3);
});

test('mail open: missing or empty env stores the event without delivery and without crashing', async t => {
  const app = await setup(t);
  delete process.env.MAIL_OPEN_WEBHOOK_HOSTS;
  delete process.env.MAIL_OPEN_IGNORE_IPS;
  app.store.webhookPut({ trigger: 'VIDEO_STARTED', webhookUrl: SIGNAL_HOOK });
  app.store.webhookPut({ trigger: 'VIDEO_FIRST_STARTED', webhookUrl: SIGNAL_HOOK });
  const video = app.ready();
  assert.equal((await app.request(`/thumbnail/${video.shortId}.gif`)).status, 302);
  const started = app.events(video.id, 'VIDEO_STARTED');
  assert.equal(started.length, 1);
  assert.equal(JSON.parse(started[0].payload).source, 'mail_open');
  assert.equal(app.outboxFor(started[0].id).length, 0);
  const first = app.events(video.id, 'VIDEO_FIRST_STARTED');
  assert.equal(first.length, 1);
  assert.equal(app.outboxFor(first[0].id).length, 0);
  process.env.MAIL_OPEN_WEBHOOK_HOSTS = '';
  process.env.MAIL_OPEN_IGNORE_IPS = '';
  const video2 = app.ready();
  await app.request(`/thumbnail/${video2.shortId}.gif`);
  const started2 = app.events(video2.id, 'VIDEO_STARTED');
  assert.equal(started2.length, 1);
  assert.equal(app.outboxFor(started2[0].id).length, 0);
  assert.equal(app.store.track(video2.shortId, 'STARTED', 's1').accepted, true);
  assert.equal(app.outboxFor(app.events(video2.id, 'VIDEO_STARTED')[1].id).length, 1);
  assert.equal(app.outboxFor(app.events(video2.id, 'VIDEO_FIRST_STARTED')[1].id).length, 1);
});
