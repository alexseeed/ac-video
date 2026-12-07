import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import { readdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { testDir } from './helpers.js';

const script = path.resolve(import.meta.dirname, '../deploy/video-domains.py');
const hostA = 'video.muster-a.example';
const hostB = 'video.muster-b.example';
const redirectA = 'https://muster-a.example/';
const redirectB = 'https://muster-b.example/start';

function run(args: string[], env: Record<string, string> = {}) {
  return new Promise<{ code: number | null; stdout: string; stderr: string }>((resolve, reject) => {
    const child = spawn('python3', [script, ...args], { env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '', stderr = '';
    child.stdout.on('data', bytes => { stdout += bytes; });
    child.stderr.on('data', bytes => { stderr += bytes; });
    child.once('error', reject);
    child.once('exit', code => resolve({ code, stdout, stderr }));
  });
}

async function files(dir: string) { return (await readdir(dir)).sort(); }

test('render schreibt je Host drei Router, TLS-Resolver und Root-Weiterleitung als 302', async () => {
  const dir = testDir('video-domains-render');
  const list = path.join(dir, 'video-domains.json'), out = path.join(dir, 'video-domains.yml');
  await writeFile(list, JSON.stringify([
    { host: hostA, redirect: redirectA, kunde: 'Muster A' },
    { host: hostB, redirect: redirectB, kunde: 'Muster B' }
  ]));
  const result = await run(['render', '--in', list, '--out', out]);
  assert.equal(result.code, 0, result.stderr);
  assert.deepEqual(await files(dir), ['video-domains.json', 'video-domains.yml']);
  const yaml = await readFile(out, 'utf8');
  for (const [host, redirect] of [[hostA, redirectA], [hostB, redirectB]]) {
    const slug = host.replaceAll('.', '-');
    assert.match(yaml, new RegExp(`^    ${slug}-secure:$`, 'm'));
    assert.ok(yaml.includes('rule: "Host(`' + host + '`)"'));
    assert.ok(yaml.includes('rule: "Host(`' + host + '`) && Path(`/`)"'));
    assert.match(yaml, new RegExp(`^    ${slug}-root:$[\\s\\S]*?^      priority: 1000$`, 'm'));
    assert.ok(yaml.includes('service: ac-video@docker'));
    assert.ok(yaml.includes('certResolver: mytlschallenge'));
    assert.ok(yaml.includes('entryPoints: ["websecure"]'));
    assert.ok(yaml.includes('entryPoints: ["web"]'));
    assert.ok(yaml.includes('redirectScheme:'));
    assert.ok(yaml.includes('redirectRegex:'));
    assert.ok(yaml.includes(`replacement: "${redirect}"`));
  }
  assert.equal((yaml.match(/permanent: false/g) ?? []).length, 4);
  assert.doesNotMatch(yaml, /permanent: true/);
  assert.equal((yaml.match(/^    [a-z0-9-]+-secure:$/gm) ?? []).length, 2);
  assert.equal((yaml.match(/^    [a-z0-9-]+-http:$/gm) ?? []).length, 2);
  assert.equal((yaml.match(/^    [a-z0-9-]+-root:$/gm) ?? []).length, 2);
});

test('render bricht bei ungueltigen Eintraegen ab und schreibt keine Datei', async () => {
  const dir = testDir('video-domains-render-bad');
  const cases: Array<[string, unknown]> = [
    ['Grossbuchstaben', [{ host: 'Video.muster-a.example', redirect: redirectA, kunde: 'Muster A' }]],
    ['Wildcard', [{ host: '*.muster-a.example', redirect: redirectA, kunde: 'Muster A' }]],
    ['kein FQDN', [{ host: 'localhost', redirect: redirectA, kunde: 'Muster A' }]],
    ['http-Weiterleitung', [{ host: hostA, redirect: 'http://muster-a.example/', kunde: 'Muster A' }]],
    ['fehlende Weiterleitung', [{ host: hostA, kunde: 'Muster A' }]],
    ['fehlender Kunde', [{ host: hostA, redirect: redirectA }]],
    ['doppelter Host', [{ host: hostA, redirect: redirectA, kunde: 'A' }, { host: hostA, redirect: redirectB, kunde: 'B' }]],
    ['keine Liste', { host: hostA }]
  ];
  for (const [name, list] of cases) {
    const listFile = path.join(dir, 'video-domains.json'), out = path.join(dir, 'video-domains.yml');
    await writeFile(listFile, JSON.stringify(list));
    const result = await run(['render', '--in', listFile, '--out', out]);
    assert.notEqual(result.code, 0, name);
    assert.deepEqual(await files(dir), ['video-domains.json'], name);
    assert.match(result.stderr, /video-domains/, name);
  }
  const listFile = path.join(dir, 'video-domains.json'), out = path.join(dir, 'video-domains.yml');
  await writeFile(listFile, 'kein json{');
  assert.notEqual((await run(['render', '--in', listFile, '--out', out])).code, 0);
  assert.deepEqual(await files(dir), ['video-domains.json']);
});

test('render mit leerer Liste schreibt gueltige leere Traefik-Datei', async () => {
  const dir = testDir('video-domains-render-empty');
  const list = path.join(dir, 'video-domains.json'), out = path.join(dir, 'video-domains.yml');
  await writeFile(list, '[]');
  const result = await run(['render', '--in', list, '--out', out]);
  assert.equal(result.code, 0, result.stderr);
  const yaml = await readFile(out, 'utf8');
  assert.ok(yaml.includes('routers: {}'));
  assert.ok(yaml.includes('middlewares: {}'));
});

type Route = { status: number; headers?: Record<string, string>; body?: string };
async function fakeHttp(t: any, routes: Record<string, Route>, seenHosts: string[]) {
  const app = createServer((request: IncomingMessage, response: ServerResponse) => {
    seenHosts.push(request.headers.host ?? '');
    const route = routes[request.url ?? ''] ?? { status: 404 };
    response.statusCode = route.status;
    for (const [name, value] of Object.entries(route.headers ?? {})) response.setHeader(name, value);
    response.end(route.body ?? '{}');
  });
  await new Promise<void>(resolve => app.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise<void>((resolve, reject) => app.close(error => error ? reject(error) : resolve())));
  return `http://127.0.0.1:${(app.address() as { port: number }).port}`;
}

async function checkSetup(t: any, routes: Record<string, Route>) {
  const dir = testDir('video-domains-check');
  const list = path.join(dir, 'video-domains.json');
  await writeFile(list, JSON.stringify([{ host: hostA, redirect: redirectA, kunde: 'Muster A' }]));
  const seenHosts: string[] = [];
  const base = await fakeHttp(t, routes, seenHosts);
  const env = { VIDEO_DOMAINS_FAKE_DNS: '72.61.94.203', VIDEO_DOMAINS_FAKE_TLS: '{"ok": true, "daysLeft": 30}', VIDEO_DOMAINS_FAKE_HTTP: base };
  const check = (extraArgs: string[] = [], extraEnv: Record<string, string> = {}) =>
    run(['check', hostA, '--in', list, ...extraArgs], { ...env, ...extraEnv });
  return { check, seenHosts };
}

const greenRoutes: Record<string, Route> = {
  '/': { status: 302, headers: { location: redirectA } },
  '/healthz': { status: 200 },
  '/video/abc123': { status: 200 },
  '/thumbnail/abc123.gif': { status: 200, headers: { 'content-type': 'image/gif' } }
};

test('check ist gruen, wenn DNS, TLS, Root, Health und Video stimmen', async t => {
  const app = await checkSetup(t, greenRoutes);
  const result = await app.check(['--video', 'abc123']);
  assert.equal(result.code, 0, result.stderr);
  const report = JSON.parse(result.stdout);
  assert.equal(report.host, hostA);
  assert.equal(report.ok, true);
  assert.equal(report.dns.ok, true);
  assert.deepEqual(report.dns.records, ['72.61.94.203']);
  assert.equal(report.tls.ok, true);
  assert.equal(report.root.ok, true);
  assert.equal(report.health.ok, true);
  assert.equal(report.video.ok, true);
  assert.ok(app.seenHosts.length > 0);
  assert.ok(app.seenHosts.every(host => host === hostA), `Host-Header: ${app.seenHosts.join(',')}`);
});

test('check ohne --video prueft kein Video', async t => {
  const app = await checkSetup(t, greenRoutes);
  const result = await app.check();
  assert.equal(result.code, 0, result.stderr);
  const report = JSON.parse(result.stdout);
  assert.equal(report.ok, true);
  assert.ok(!('video' in report));
});

test('check meldet jeden roten Teil einzeln', async t => {
  const app = await checkSetup(t, greenRoutes);
  const dns = JSON.parse((await app.check([], { VIDEO_DOMAINS_FAKE_DNS: '72.61.94.203,93.184.216.34' })).stdout);
  assert.equal(dns.ok, false); assert.equal(dns.dns.ok, false); assert.equal(dns.tls.ok, true); assert.equal(dns.root.ok, true); assert.equal(dns.health.ok, true);
  const tls = JSON.parse((await app.check([], { VIDEO_DOMAINS_FAKE_TLS: '{"ok": false, "detail": "abgelaufen"}' })).stdout);
  assert.equal(tls.ok, false); assert.equal(tls.tls.ok, false); assert.equal(tls.dns.ok, true);
  const short = JSON.parse((await app.check([], { VIDEO_DOMAINS_FAKE_TLS: '{"ok": true, "daysLeft": 3}' })).stdout);
  assert.equal(short.ok, false); assert.equal(short.tls.ok, false);
});

test('check meldet falsche HTTP-Antworten rot', async t => {
  const root = await checkSetup(t, { ...greenRoutes, '/': { status: 200 } });
  const rootReport = JSON.parse((await root.check()).stdout);
  assert.equal(rootReport.ok, false); assert.equal(rootReport.root.ok, false); assert.equal(rootReport.health.ok, true);
  const location = await checkSetup(t, { ...greenRoutes, '/': { status: 302, headers: { location: 'https://falsch.example/' } } });
  assert.equal(JSON.parse((await location.check()).stdout).root.ok, false);
  const health = await checkSetup(t, { ...greenRoutes, '/healthz': { status: 500 } });
  const healthReport = JSON.parse((await health.check()).stdout);
  assert.equal(healthReport.ok, false); assert.equal(healthReport.health.ok, false); assert.equal(healthReport.root.ok, true);
  const gif = await checkSetup(t, { ...greenRoutes, '/thumbnail/abc123.gif': { status: 200, headers: { 'content-type': 'text/html' } } });
  const gifReport = JSON.parse((await gif.check(['--video', 'abc123'])).stdout);
  assert.equal(gifReport.ok, false); assert.equal(gifReport.video.ok, false);
  const page = await checkSetup(t, { ...greenRoutes, '/video/abc123': { status: 404 } });
  assert.equal(JSON.parse((await page.check(['--video', 'abc123'])).stdout).video.ok, false);
});

test('check bricht ab, wenn der Host nicht in der Liste steht', async () => {
  const dir = testDir('video-domains-check-miss');
  const list = path.join(dir, 'video-domains.json');
  await writeFile(list, JSON.stringify([{ host: hostA, redirect: redirectA, kunde: 'Muster A' }]));
  const result = await run(['check', 'video.unbekannt.example', '--in', list]);
  assert.notEqual(result.code, 0);
  assert.match(result.stderr, /unbekannt/);
});

test('render mit pfade_nach leitet alle Pfade dauerhaft auf den neuen Host um, Root bleibt beim Kunden', async () => {
  const dir = testDir('video-domains-render-pfade');
  const list = path.join(dir, 'video-domains.json'), out = path.join(dir, 'video-domains.yml');
  await writeFile(list, JSON.stringify([
    { host: hostA, redirect: redirectA, kunde: 'Muster A', pfade_nach: 'https://videos.muster-neu.example' },
    { host: hostB, redirect: redirectB, kunde: 'Muster B' }
  ]));
  const result = await run(['render', '--in', list, '--out', out]);
  assert.equal(result.code, 0, result.stderr);
  const yaml = await readFile(out, 'utf8');
  const slugA = hostA.replaceAll('.', '-'), slugB = hostB.replaceAll('.', '-');
  assert.ok(yaml.includes(`    ${slugA}-secure:\n      rule: "Host(\`${hostA}\`)"\n      entryPoints: ["websecure"]\n      middlewares: ["${slugA}-to-acv"]\n      service: ac-video@docker\n`));
  assert.ok(yaml.includes(`    ${slugA}-to-acv:\n      redirectRegex:\n        regex: "^https?://video\\\\.muster-a\\\\.example/(.*)"\n        replacement: "https://videos.muster-neu.example/\${1}"\n        permanent: true\n`));
  assert.ok(!yaml.includes(`${slugB}-to-acv`));
  assert.match(yaml, new RegExp(`^    ${slugA}-root:$[\\s\\S]*?^      priority: 1000$`, 'm'));
  const bad = path.join(dir, 'bad.json');
  for (const pfade of ['http://videos.muster-neu.example', 'https://videos.muster-neu.example/pfad', 'kein-url']) {
    await writeFile(bad, JSON.stringify([{ host: hostA, redirect: redirectA, kunde: 'Muster A', pfade_nach: pfade }]));
    assert.notEqual((await run(['render', '--in', bad, '--out', path.join(dir, 'bad.yml')])).code, 0, pfade);
  }
});
