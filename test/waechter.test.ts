import test from 'node:test';
import assert from 'node:assert/strict';
import Database from 'better-sqlite3';
import { spawn } from 'node:child_process';
import { chmod, readFile, writeFile } from 'node:fs/promises';
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import path from 'node:path';
import { campaignFixture, testDir } from './helpers.js';
import { Store } from '../src/store.js';

const script = path.resolve(import.meta.dirname, '../deploy/ac-video-waechter.py');
const key = 'waechter-fixture-key';
const stalled = (n: number, m: number) => `ac-video steht: ${n} Videos warten, seit ${m} Minuten keine Bewegung. Bitte die Worker prüfen.`;
const unreachable = 'ac-video antwortet nicht. Videos können gerade nicht erstellt werden. Bitte den Server prüfen.';
const deferred = (n: number) => `ac-video: ${n} Videos warten seit über 24 Stunden auf einen freien Rechner. Bitte den Freigabe-Timer prüfen.`;
const recovered = 'ac-video läuft wieder.';
const viewerOutbox = (n: number) => `ac-video: ${n} Zuschauer-Signal(e) nicht zugestellt (Bridge lehnte ab oder war nicht erreichbar). Bitte Outbox/View-Bridge prüfen, damit kein Zuschauer verloren geht.`;
const viewerBridge = (n: number, status: string) => `View-Bridge: ${n} Zuschauer-Ereignis(se) nicht an n8n/Close weitergeleitet (${status}). Bitte Warteschlange prüfen und nachliefern.`;

function ops(queued: number, rendering: number, claimAgoMin: number | null, completeAgoMin: number | null) {
  const stamp = (ago: number | null) => ago === null ? null : new Date(Date.now() - ago * 60_000).toISOString();
  return { queue: { queued, rendering }, worker: { lastClaimAt: stamp(claimAgoMin), lastCompleteAt: stamp(completeAgoMin) } };
}
function opsDeferred(queued: number, rendering: number, claimAgoMin: number | null, completeAgoMin: number | null, deferredCount: number, deferredAgoMin: number | null) {
  const base = ops(queued, rendering, claimAgoMin, completeAgoMin);
  const stamp = deferredAgoMin === null ? null : new Date(Date.now() - deferredAgoMin * 60_000).toISOString();
  return { ...base, queue: { ...base.queue, deferred: deferredCount, oldestDeferredAt: stamp } };
}
function opsOutbox(queued: number, rendering: number, claimAgoMin: number | null, completeAgoMin: number | null, rejected: number, dead: number) {
  return { ...ops(queued, rendering, claimAgoMin, completeAgoMin), outbox: { pending: 0, rejected, dead, oldestPendingAt: null } };
}
function seedBridge(file: string, statuses: string[]) {
  const db = new Database(file);
  db.exec('CREATE TABLE bridge_queue(event_key TEXT, video_id TEXT, payload_json TEXT, status TEXT, attempts INTEGER, next_attempt_at INTEGER, created_at INTEGER, updated_at INTEGER)');
  const insert = db.prepare('INSERT INTO bridge_queue VALUES(?,?,?,?,?,?,?,?)');
  statuses.forEach((status, i) => insert.run(`k${i}`, `v${i}`, '{}', status, 0, 0, 0, 0));
  db.close();
}
function addBridge(file: string, status: string) {
  const db = new Database(file);
  db.prepare('INSERT INTO bridge_queue VALUES(?,?,?,?,?,?,?,?)').run(`k${Date.now()}`, 'v', '{}', status, 0, 0, 0, 0);
  db.close();
}

async function setup(t: any) {
  const dir = testDir('waechter');
  const envFile = path.join(dir, 'test.env');
  await writeFile(envFile, `OTHER=1\nAPI_KEYS=${key},second-fixture-key\n`);
  const alertBin = path.join(dir, 'ops-alert');
  // Alle Argumente loggen: ein --handlung-Flag wuerde jeden exakten Textvergleich unten brechen.
  await writeFile(alertBin, '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$WAECHTER_ALERT_LOG"\n');
  await chmod(alertBin, 0o755);
  const failingBin = path.join(dir, 'ops-alert-fail');
  await writeFile(failingBin, '#!/bin/sh\nexit 3\n');
  await chmod(failingBin, 0o755);
  const alertLog = path.join(dir, 'alerts.log');
  const statePath = path.join(dir, 'state.json');
  const requests: string[] = [];
  const seenKeys: Array<string | string[] | undefined> = [];
  let handler: (request: IncomingMessage, response: ServerResponse) => void = (_request, response) => {
    response.statusCode = 500; response.end('{}');
  };
  const app = createServer((request, response) => {
    requests.push(`${request.method} ${request.url}`);
    seenKeys.push(request.headers['x-api-key']);
    try { handler(request, response); } catch { response.statusCode = 500; response.end('{}'); }
  });
  await new Promise<void>(resolve => app.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise<void>((resolve, reject) => app.close(error => error ? reject(error) : resolve())));
  const url = `http://127.0.0.1:${(app.address() as { port: number }).port}`;
  const baseEnv = { AC_VIDEO_ENV_FILE: envFile, AC_VIDEO_URL: url, AC_VIDEO_WAECHTER_STATE: statePath, OPS_ALERT_BIN: alertBin, WAECHTER_ALERT_LOG: alertLog };
  const run = (extra: Record<string, string> = {}) => new Promise<{ code: number | null; stdout: string; stderr: string }>((resolve, reject) => {
    const child = spawn('python3', [script], { env: { ...process.env, ...baseEnv, ...extra }, stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '', stderr = '';
    child.stdout.on('data', bytes => { stdout += bytes; });
    child.stderr.on('data', bytes => { stderr += bytes; });
    child.once('error', reject);
    child.once('exit', code => {
      assert.doesNotMatch(stdout + stderr, /waechter-fixture-key/, 'Ausgaben dürfen den Schlüssel nicht enthalten');
      resolve({ code, stdout, stderr });
    });
  });
  const alerts = async () => {
    let text = '';
    try { text = await readFile(alertLog, 'utf8'); } catch { return []; }
    assert.doesNotMatch(text, /waechter-fixture-key/, 'Meldungen dürfen den Schlüssel nicht enthalten');
    return text.split('\n').filter(line => line.length > 0);
  };
  const serve = (body: unknown) => {
    handler = (_request, response) => { response.setHeader('content-type', 'application/json'); response.end(JSON.stringify(body)); };
  };
  const serveRaw = (raw: string) => {
    handler = (_request, response) => { response.setHeader('content-type', 'application/json'); response.end(raw); };
  };
  return { statePath, failingBin, requests, seenKeys, run, alerts, serve, serveRaw };
}

test('waechter meldet nichts, wenn nichts wartet, egal wie alt die Zeitstempel sind', async t => {
  const app = await setup(t);
  await writeFile(app.statePath, 'kaputt{');
  app.serve(ops(0, 0, 2880, 2880));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), []);
});

test('waechter meldet stehenden Worker einmal mit Anzahl und Minuten', async t => {
  const app = await setup(t);
  app.serve(ops(2, 1, 20, 25));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [stalled(3, 20)]);
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [stalled(3, 20)]);
  assert.deepEqual(app.requests, ['GET /api/platform/v1/ops', 'GET /api/platform/v1/ops']);
  assert.deepEqual(app.seenKeys, [key, key]);
});

test('waechter meldet erneut, wenn die gespeicherte Meldung 61 Minuten alt ist', async t => {
  const app = await setup(t);
  app.serve(ops(1, 0, 90, 90));
  await writeFile(app.statePath, JSON.stringify({ active: 'stalled', alertedAt: Math.floor(Date.now() / 1000) - 61 * 60, failures: 0 }));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [stalled(1, 90)]);
  const state = JSON.parse(await readFile(app.statePath, 'utf8'));
  assert.ok(Math.abs(state.alertedAt - Date.now() / 1000) < 120);
});

test('waechter meldet einmal läuft wieder nach Bewegung', async t => {
  const app = await setup(t);
  app.serve(ops(2, 0, 20, 25));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [stalled(2, 20)]);
  app.serve(ops(2, 0, 1, 20));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [stalled(2, 20), recovered]);
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [stalled(2, 20), recovered]);
});

test('waechter meldet nichts bei Abschluss vor 3 Minuten trotz wartender Videos', async t => {
  const app = await setup(t);
  app.serve(ops(2, 0, 60, 3));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), []);
});

test('waechter meldet erst beim zweiten Fehlschlag ohne Server', async t => {
  const app = await setup(t);
  const reservation = createServer(() => {});
  await new Promise<void>(resolve => reservation.listen(0, '127.0.0.1', resolve));
  const port = (reservation.address() as { port: number }).port;
  await new Promise<void>((resolve, reject) => reservation.close(error => error ? reject(error) : resolve()));
  const dead = `http://127.0.0.1:${port}`;
  assert.equal((await app.run({ AC_VIDEO_URL: dead })).code, 0);
  assert.deepEqual(await app.alerts(), []);
  assert.equal((await app.run({ AC_VIDEO_URL: dead })).code, 0);
  assert.deepEqual(await app.alerts(), [unreachable]);
});

test('waechter zählt ungültiges JSON wie einen Fehlschlag', async t => {
  const app = await setup(t);
  app.serveRaw('kein-json{');
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), []);
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [unreachable]);
  app.serve(ops(0, 0, 60, 60));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [unreachable, recovered]);
});

test('scheiternder Versand: Fehlercode, Zustand unverändert, nächster Lauf meldet', async t => {
  const app = await setup(t);
  app.serve(ops(1, 0, 20, 30));
  await writeFile(app.statePath, '{"sentinel":true}');
  assert.notEqual((await app.run({ OPS_ALERT_BIN: app.failingBin })).code, 0);
  assert.deepEqual(await app.alerts(), []);
  assert.equal(await readFile(app.statePath, 'utf8'), '{"sentinel":true}');
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [stalled(1, 20)]);
});

test('waechter meldet keinen Stillstand, wenn nur Backoff-Videos warten', async t => {
  const app = await setup(t);
  const now = Date.parse('2026-11-28T10:00:00.000Z');
  const store = new Store({ dataDir: testDir('waechter-backoff'), publicBaseUrl: 'http://localhost', now: () => now });
  t.after(() => store.close());
  const id = campaignFixture().id;
  store.campaignPut(campaignFixture(), 12);
  const video = store.upsertVideo(id, { variables: { capture_url: 'http://localhost' } });
  const job = store.claim(1)[0]; assert.equal(job.id, video.id);
  store.fail(job.id, 'website_unreachable', job.leaseToken);
  const ops = store.platformOps();
  assert.equal(ops.queue.retryWaiting, 1);
  const stale = new Date(Date.now() - 2 * 24 * 60 * 60_000).toISOString();
  app.serve({ ...ops, worker: { lastClaimAt: stale, lastCompleteAt: stale } });
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), []);
});

test('waechter meldet keinen Stillstand, wenn nur zurückgestellte Videos warten', async t => {
  const app = await setup(t);
  app.serve(opsDeferred(0, 0, 2880, 2880, 5, 60));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), []);
});

test('waechter meldet über 24 Stunden alte deferred-Videos einmal und entwarnt nach Freigabe', async t => {
  const app = await setup(t);
  app.serve(opsDeferred(0, 0, 1, 1, 2, 25 * 60));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [deferred(2)]);
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [deferred(2)]);
  app.serve(opsDeferred(0, 0, 1, 1, 0, null));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [deferred(2), recovered]);
});

test('waechter wiederholt die deferred-Meldung nach 61 Minuten', async t => {
  const app = await setup(t);
  app.serve(opsDeferred(0, 0, 1, 1, 3, 30 * 60));
  await writeFile(app.statePath, JSON.stringify({ active: 'deferred', alertedAt: Math.floor(Date.now() / 1000) - 61 * 60, failures: 0 }));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [deferred(3)]);
});

test('AC_VIDEO_WAECHTER_MINUTEN überschreibt die Schwelle', async t => {
  const app = await setup(t);
  app.serve(ops(1, 0, 20, 25));
  assert.equal((await app.run({ AC_VIDEO_WAECHTER_MINUTEN: '30' })).code, 0);
  assert.deepEqual(await app.alerts(), []);
  assert.equal((await app.run({ AC_VIDEO_WAECHTER_MINUTEN: '10' })).code, 0);
  assert.deepEqual(await app.alerts(), [stalled(1, 20)]);
});

test('erster Lauf speichert Zuschauer-Stände ohne Meldung', async t => {
  const app = await setup(t);
  const queueDb = path.join(path.dirname(app.statePath), 'bridge.sqlite3');
  seedBridge(queueDb, ['dead', 'halted', 'pending']);
  app.serve(opsOutbox(0, 0, 60, 60, 2, 1));
  assert.equal((await app.run({ AC_VIDEO_VIEWER_QUEUE_DB: queueDb })).code, 0);
  assert.deepEqual(await app.alerts(), []);
  const state = JSON.parse(await readFile(app.statePath, 'utf8'));
  assert.equal(state.outboxLost, 3);
  assert.equal(state.bridgeDead, 1);
  assert.equal(state.bridgeHalted, 1);
});

test('Anstieg der Outbox meldet einmal, gleicher Stand nicht erneut', async t => {
  const app = await setup(t);
  app.serve(opsOutbox(0, 0, 60, 60, 2, 1));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), []);
  app.serve(opsOutbox(0, 0, 60, 60, 3, 2));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [viewerOutbox(2)]);
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [viewerOutbox(2)]);
});

test('sinkende Outbox-Summe wird still übernommen', async t => {
  const app = await setup(t);
  await writeFile(app.statePath, JSON.stringify({ active: null, alertedAt: null, failures: 0, outboxLost: 5 }));
  app.serve(opsOutbox(0, 0, 60, 60, 1, 1));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), []);
  assert.equal(JSON.parse(await readFile(app.statePath, 'utf8')).outboxLost, 2);
});

test('unerreichbarer Server lässt den Outbox-Stand unverändert', async t => {
  const app = await setup(t);
  await writeFile(app.statePath, JSON.stringify({ active: null, alertedAt: null, failures: 1, outboxLost: 3 }));
  const reservation = createServer(() => {});
  await new Promise<void>(resolve => reservation.listen(0, '127.0.0.1', resolve));
  const port = (reservation.address() as { port: number }).port;
  await new Promise<void>((resolve, reject) => reservation.close(error => error ? reject(error) : resolve()));
  assert.equal((await app.run({ AC_VIDEO_URL: `http://127.0.0.1:${port}` })).code, 0);
  assert.deepEqual(await app.alerts(), [unreachable]);
  const state = JSON.parse(await readFile(app.statePath, 'utf8'));
  assert.equal(state.outboxLost, 3);
  assert.equal(state.failures, 2);
});

test('Bridge-Anstieg meldet mit Status nach stillem Erstlauf', async t => {
  const app = await setup(t);
  const queueDb = path.join(path.dirname(app.statePath), 'bridge.sqlite3');
  seedBridge(queueDb, ['dead']);
  app.serve(ops(0, 0, 60, 60));
  assert.equal((await app.run({ AC_VIDEO_VIEWER_QUEUE_DB: queueDb })).code, 0);
  assert.deepEqual(await app.alerts(), []);
  addBridge(queueDb, 'dead');
  assert.equal((await app.run({ AC_VIDEO_VIEWER_QUEUE_DB: queueDb })).code, 0);
  assert.deepEqual(await app.alerts(), [viewerBridge(1, 'dead')]);
  addBridge(queueDb, 'halted');
  assert.equal((await app.run({ AC_VIDEO_VIEWER_QUEUE_DB: queueDb })).code, 0);
  assert.deepEqual(await app.alerts(), [viewerBridge(1, 'dead'), viewerBridge(1, 'halted')]);
});

test('fehlende Bridge-DB wird still übersprungen', async t => {
  const app = await setup(t);
  app.serve(ops(0, 0, 60, 60));
  assert.equal((await app.run({ AC_VIDEO_VIEWER_QUEUE_DB: path.join(path.dirname(app.statePath), 'fehlt.sqlite3') })).code, 0);
  assert.deepEqual(await app.alerts(), []);
});

test('Stillstand und Zuschauer-Signal im selben Lauf', async t => {
  const app = await setup(t);
  await writeFile(app.statePath, JSON.stringify({ active: null, alertedAt: null, failures: 0, outboxLost: 3 }));
  app.serve(opsOutbox(2, 1, 20, 25, 3, 1));
  assert.equal((await app.run()).code, 0);
  assert.deepEqual(await app.alerts(), [stalled(3, 20), viewerOutbox(1)]);
});

test('waechter-Meldungen sind worker-neutral ohne Air', () => {
  assert.doesNotMatch(stalled(3, 20), /Air/);
  assert.doesNotMatch(deferred(2), /Air/);
});
