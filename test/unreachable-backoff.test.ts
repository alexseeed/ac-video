import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { Campaign, DEFAULT_DATA_DIR } from '../src/model.js';
import { Store } from '../src/store.js';

const START = '2026-11-28T10:00:00.000Z';
const MIN_15 = 15 * 60_000;
const HOURS_2 = 2 * 3_600_000;

function campaign(id: string, priority?: number): Campaign {
  return { id, name: `Campaign ${id}`, baseVideo: 'base.mp4',
    output: { width: 1920, height: 1080, fps: 30 }, bubble: { corner: 'bottom-right', diameterPct: 30, marginPct: 4 },
    pages: [{ type: 'website', variable: 'website_0', start: 0, end: 1 }], leadSchemaMapping: { website: 'capture_url' },
    ...(priority === undefined ? {} : { priority }),
    landing: { title: 'Video', text: '', ctaLabel: 'Termin', ctaUrl: 'https://example.invalid/book', brandColor: '#123456', imprintUrl: '', privacyUrl: '' } };
}
function setup(t: any) {
  const directory = join(DEFAULT_DATA_DIR, 'phase3', 'tests'); mkdirSync(directory, { recursive: true });
  const dataDir = mkdtempSync(join(directory, 'backoff-')); let now = Date.parse(START);
  const store = new Store({ dataDir, publicBaseUrl: 'http://localhost:4321', now: () => now });
  store.campaignPut(campaign('backoff'), 1);
  t.after(() => { store.close(); rmSync(dataDir, { recursive: true, force: true }); });
  return { store, at: () => now, advance(ms: number) { now += ms; } };
}
type State = ReturnType<typeof setup>;
const lead = (uid: string) => ({ capture_url: 'https://example.invalid/', originalUid: uid });
function queue(state: State, uid: string, campaignId = 'backoff') {
  return state.store.upsertVideo(campaignId, { variables: lead(uid) });
}
function unrenderable(state: State, id: string) {
  return (state.store.db.prepare("SELECT count(*) n FROM events WHERE video_id=? AND trigger='VIDEO_UNRENDERABLE'").get(id) as any).n;
}
function complete(state: State, job: any) {
  state.store.complete(job.id, { muxAssetId: 'asset', playbackId: 'playback', videoFileUrl: 'https://stream.mux.com/playback/highest.mp4',
    backgroundRecordedAt: '2026-11-28T00:00:00.000Z', durationSec: 1, leaseToken: job.leaseToken });
}

test('website_unreachable waits 15 minutes after the first failure', t => {
  const state = setup(t); const video = queue(state, 'wait-1');
  const job = state.store.claim(1)[0];
  assert.equal(state.store.fail(job.id, 'website_unreachable', job.leaseToken).status, 'queued');
  assert.equal(state.store.video(video.id).retryAt, new Date(state.at() + MIN_15).toISOString());
  assert.equal(unrenderable(state, video.id), 0);
  state.advance(MIN_15 - 60_000);
  assert.deepEqual(state.store.claim(1), []);
  state.advance(60_000);
  const retry = state.store.claim(1)[0];
  assert.equal(retry.id, video.id); assert.equal(retry.attempts, 2);
  assert.equal('retryAt' in state.store.video(video.id), false);
});

test('website_unreachable waits 2 hours after the second failure, then fails finally with one event', t => {
  const state = setup(t); const video = queue(state, 'wait-2');
  let job = state.store.claim(1)[0];
  state.store.fail(job.id, 'website_unreachable', job.leaseToken);
  state.advance(MIN_15);
  job = state.store.claim(1)[0];
  assert.equal(state.store.fail(job.id, 'website_unreachable', job.leaseToken).status, 'queued');
  assert.equal(state.store.video(video.id).retryAt, new Date(state.at() + HOURS_2).toISOString());
  assert.equal(unrenderable(state, video.id), 0);
  state.advance(HOURS_2 - 1);
  assert.deepEqual(state.store.claim(1), []);
  state.advance(1);
  job = state.store.claim(1)[0]; assert.equal(job.id, video.id);
  assert.equal(state.store.fail(job.id, 'website_unreachable', job.leaseToken).status, 'failed');
  assert.equal(state.store.video(video.id).failureReason, 'website_unreachable');
  assert.equal(unrenderable(state, video.id), 1);
  assert.deepEqual(state.store.claim(1), []);
});

test('a second-attempt success never reports unrenderable', t => {
  const state = setup(t); const video = queue(state, 'recover-1');
  const job = state.store.claim(1)[0];
  state.store.fail(job.id, 'website_unreachable', job.leaseToken);
  state.advance(MIN_15);
  complete(state, state.store.claim(1)[0]);
  assert.equal(state.store.video(video.id).status, 'rendered');
  assert.equal(unrenderable(state, video.id), 0);
});

test('render_failed stays immediately claimable without retryAt', t => {
  const state = setup(t); const video = queue(state, 'plain-1');
  const job = state.store.claim(1)[0];
  assert.equal(state.store.fail(job.id, 'render_failed', job.leaseToken).status, 'queued');
  assert.equal('retryAt' in state.store.video(video.id), false);
  assert.equal(state.store.claim(1)[0].id, video.id);
});

test('a waiting backoff video does not block other videos', t => {
  const state = setup(t); const waiting = queue(state, 'waiting-1');
  const job = state.store.claim(1)[0]; assert.equal(job.id, waiting.id);
  state.store.fail(job.id, 'website_unreachable', job.leaseToken);
  const fresh = queue(state, 'fresh-1');
  assert.deepEqual(state.store.claim(2).map(item => item.id), [fresh.id]);
});

test('higher priority with expired retryAt wins over lower priority', t => {
  const state = setup(t);
  state.store.campaignPut(campaign('high', 1), 1); state.store.campaignPut(campaign('low', 0), 1);
  const important = queue(state, 'important-1', 'high');
  const job = state.store.claim(1)[0]; assert.equal(job.id, important.id);
  state.store.fail(job.id, 'website_unreachable', job.leaseToken);
  state.advance(MIN_15);
  const casual = queue(state, 'casual-1', 'low');
  assert.deepEqual(state.store.claim(2).map(item => item.id), [important.id, casual.id]);
});

test('lease expiry sets no backoff', t => {
  const state = setup(t); const video = queue(state, 'lease-1');
  state.store.claim(1);
  state.advance(30 * 60_000);
  const retry = state.store.claim(1)[0];
  assert.equal(retry.id, video.id); assert.equal(retry.attempts, 2);
  assert.equal('retryAt' in state.store.video(video.id), false);
});

test('retryVideo clears retryAt and makes the video claimable', t => {
  const state = setup(t); const video = queue(state, 'manual-1');
  const job = state.store.claim(1)[0];
  state.store.fail(job.id, 'website_unreachable', job.leaseToken);
  assert.ok(state.store.video(video.id).retryAt);
  state.store.retryVideo('backoff', video.id);
  assert.equal('retryAt' in state.store.video(video.id), false);
  assert.equal(state.store.claim(1)[0].id, video.id);
});

test('releaseDeferredVideos clears retryAt', t => {
  const state = setup(t);
  const before = process.env.DEFERRED_RETRY_CAMPAIGNS;
  process.env.DEFERRED_RETRY_CAMPAIGNS = 'backoff';
  t.after(() => { if (before === undefined) delete process.env.DEFERRED_RETRY_CAMPAIGNS; else process.env.DEFERRED_RETRY_CAMPAIGNS = before; });
  const video = queue(state, 'deferred-1');
  for (let attempt = 1; attempt <= 3; attempt++) { const job = state.store.claim(1)[0]; state.store.fail(job.id, 'render_failed', job.leaseToken); }
  assert.equal(state.store.video(video.id).status, 'deferred');
  const stored = state.store.video(video.id); stored.retryAt = new Date(state.at() + MIN_15).toISOString();
  state.store.db.prepare('UPDATE videos SET data=? WHERE id=?').run(JSON.stringify(stored), video.id);
  assert.deepEqual(state.store.releaseDeferredVideos('backoff', 10), { released: 1, remaining: 0 });
  assert.equal('retryAt' in state.store.video(video.id), false);
});

test('ops hides waiting backoff videos from queued and reports retryWaiting with nextRetryAt', t => {
  const state = setup(t);
  const first = queue(state, 'ops-1');
  const job = state.store.claim(1)[0]; assert.equal(job.id, first.id);
  state.store.fail(job.id, 'website_unreachable', job.leaseToken);
  const firstRetryAt = state.store.video(first.id).retryAt;
  state.advance(60_000);
  const second = queue(state, 'ops-2');
  const next = state.store.claim(1)[0]; assert.equal(next.id, second.id);
  state.store.fail(next.id, 'website_unreachable', next.leaseToken);
  const ops = state.store.platformOps().queue;
  assert.equal(ops.queued, 0); assert.equal(ops.rendering, 0);
  assert.equal(ops.retryWaiting, 2); assert.equal(ops.nextRetryAt, firstRetryAt);
  assert.equal(ops.oldestQueuedAt, null);
});

test('campaign counts exclude waiting backoff videos and report retryWaiting', t => {
  const state = setup(t);
  const waiting = queue(state, 'count-waiting');
  const job = state.store.claim(1)[0]; assert.equal(job.id, waiting.id);
  state.store.fail(job.id, 'website_unreachable', job.leaseToken);
  queue(state, 'count-fresh');
  assert.deepEqual(state.store.platformCampaign('backoff').counts.queued, 1);
  assert.deepEqual(state.store.platformCampaign('backoff').counts.retryWaiting, 1);
});

test('a waiting video still lists as QUEUED', t => {
  const state = setup(t); const video = queue(state, 'listed-1');
  const job = state.store.claim(1)[0];
  state.store.fail(job.id, 'website_unreachable', job.leaseToken);
  const listed = state.store.listVideos('backoff').videos.find((row: any) => row._id === video.id)!;
  assert.equal(listed.renderingStatus, 'QUEUED');
});
