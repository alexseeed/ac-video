import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { writeFile } from 'node:fs/promises';
import path from 'node:path';
import { Store } from '../src/store.js';
import { campaignFixture, testDir } from './helpers.js';

const script = path.resolve(import.meta.dirname, '../deploy/ac-video-retry-release.py');
const plist = path.resolve(import.meta.dirname, '../deploy/com.agentur-consulting.ac-video-retry-release.plist');

function run(args: string[]): Promise<{ code: number | null; stdout: string; stderr: string }> {
  return new Promise((resolve, reject) => {
    const child = spawn('python3', args, { stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '', stderr = '';
    child.stdout.on('data', bytes => { stdout += bytes; });
    child.stderr.on('data', bytes => { stderr += bytes; });
    child.once('error', reject);
    child.once('exit', code => resolve({ code, stdout, stderr }));
  });
}

test('retry-release Selbsttest prüft Last, Vorrang und Freigabe ohne Netz', async () => {
  const result = await run([script, '--self-test']);
  assert.equal(result.code, 0, result.stderr);
  assert.match(result.stdout, /Selbsttest: \d+ Pruefungen bestanden/);
});

test('retry-release sieht wartende Backoff-Videos nicht als Stau', async t => {
  const now = Date.parse('2026-11-28T10:00:00.000Z');
  const store = new Store({ dataDir: testDir('retry-release-backoff'), publicBaseUrl: 'http://localhost', now: () => now });
  t.after(() => store.close());
  const id = campaignFixture().id;
  store.campaignPut(campaignFixture(), 12);
  const video = store.upsertVideo(id, { variables: { capture_url: 'http://localhost' } });
  const job = store.claim(1)[0]; assert.equal(job.id, video.id);
  store.fail(job.id, 'website_unreachable', job.leaseToken);
  const detail = store.platformCampaign(id);
  assert.equal(detail.counts.retryWaiting, 1);
  const server = createServer((request, response) => {
    if (request.method === 'GET' && request.url === `/api/platform/v1/campaigns/${id}`) {
      response.setHeader('content-type', 'application/json'); response.end(JSON.stringify(detail));
    } else { response.statusCode = 404; response.end('{}'); }
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve())));
  const baseUrl = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  const envFile = path.join(testDir('retry-release-env'), 'controller.env');
  await writeFile(envFile, `SERVER_URL=${baseUrl}\nAPI_KEY=retry-release-backoff-fixture\n`);
  const result = await run([script, '--env-file', envFile, '--campaign', id, '--batch', '4', '--max-load', '1000000']);
  assert.equal(result.code, 0, result.stderr);
  const line = JSON.parse(result.stdout.trim());
  assert.deepEqual({ released: line.released, remaining: line.remaining, skipped: line.skipped, forced: line.forced },
    { released: 0, remaining: 0, skipped: null, forced: false });
  assert.doesNotMatch(result.stdout + result.stderr, /retry-release-backoff-fixture/);
});

test('retry-release plist läuft alle 10 Minuten aus ~/ac-video-worker ins Log', async () => {
  const check = 'import plistlib,sys; d=plistlib.load(open(sys.argv[1],"rb")); '
    + 'assert d["Label"]=="com.agentur-consulting.ac-video-retry-release", d; assert d["StartInterval"]==600, d; '
    + 'args=d["ProgramArguments"]; assert args[0]=="/usr/bin/python3" and args[1].endswith("/ac-video-worker/app/deploy/ac-video-retry-release.py"), args; '
    + 'assert "/Volumes/" not in " ".join(args), args; '
    + 'assert d["StandardOutPath"].endswith("/ac-video-worker/data/logs/retry-release.log"), d; '
    + 'assert d["StandardErrorPath"]==d["StandardOutPath"], d';
  const result = await run(['-c', check, plist]);
  assert.equal(result.code, 0, result.stderr);
});
