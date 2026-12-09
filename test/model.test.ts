import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, readFileSync, rmSync, symlinkSync } from 'node:fs';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { deriveSchema, escapeHtml, randomId, safeHttpUrl, validateCampaign } from '../src/model.js';
import { campaignFixture, testDir } from './helpers.js';

test('campaign schema matches research fixture exactly; invalid timeline, asset, URL and CSS rejected', () => {
  const c = campaignFixture(); validateCampaign(c, 12);
  const fixture = JSON.parse(readFileSync(new URL('./fixtures/research/pl-schema-tciwZz9Kl8bSS12tOOFkg.json', import.meta.url), 'utf8'));
  assert.deepEqual(deriveSchema(c), fixture.variableSchema);
  for (const mutate of [
    (v: any) => v.pages[0].start = 1, (v: any) => v.pages[1].start = 5,
    (v: any) => v.pages[2].end = 11, (v: any) => v.pages[0].type = 'unknown',
    (v: any) => v.baseVideo = '../base.mp4', (v: any) => v.landing.ctaUrl = 'javascript:alert(1)',
    (v: any) => v.landing.brandColor = 'red;display:none', (v: any) => v.output.width = 1919,
    (v: any) => v.bubble.diameterPct = Infinity, (v: any) => v.titleTemplate = 42, (v: any) => v.pages[0].label = 42,
    (v: any) => v.pages[0].scroll = [[0, 2, 9000]], (v: any) => v.pages[0].scroll = [[1, 3, 200], [2, 4, 200]],
    (v: any) => v.pages[0].scroll = [[0, 5, 200]], (v: any) => v.pages[1].header = '../evil.png', (v: any) => v.landing.ctaColor = 'red',
    (v: any) => v.landing.creatorName = 42, (v: any) => v.bubble.shadowOpacity = 2,
  ]) { const bad = structuredClone(c); mutate(bad); assert.throws(() => validateCampaign(bad, 12)); }
});
test('campaign video bitrate is optional and bounded to whole kilobits between 500 and 8000', () => {
  const base = campaignFixture(); validateCampaign(base, 12);
  for (const videoBitrateKbps of [500, 4500, 8000]) validateCampaign(campaignFixture({ output: { width: 1920, height: 1080, fps: 30, videoBitrateKbps } }), 12);
  for (const videoBitrateKbps of [0, 499, 8001, 4500.5, NaN, '4500', null]) {
    const bad = structuredClone(base); (bad.output as any).videoBitrateKbps = videoBitrateKbps;
    assert.throws(() => validateCampaign(bad, 12));
  }
});
test('campaign head HTML and priority are optional and bounded', () => {
  const base = campaignFixture(); validateCampaign(base, 12);
  validateCampaign(campaignFixture({ priority: 0 }), 12);
  validateCampaign(campaignFixture({ priority: 10 }), 12);
  const headed = campaignFixture(); headed.landing.headHtml = '<script>fbq()</script><noscript></noscript>';
  validateCampaign(headed, 12);
  const maxed = campaignFixture(); maxed.landing.headHtml = 'x'.repeat(20000);
  validateCampaign(maxed, 12);
  for (const mutate of [
    (v: any) => v.priority = -1, (v: any) => v.priority = 11, (v: any) => v.priority = 1.5,
    (v: any) => v.priority = '1', (v: any) => v.priority = NaN, (v: any) => v.priority = null,
    (v: any) => v.landing.headHtml = 'x'.repeat(20001),
    (v: any) => v.landing.headHtml = 42, (v: any) => v.landing.headHtml = null, (v: any) => v.landing.headHtml = {},
  ]) { const bad = structuredClone(base); mutate(bad); assert.throws(() => validateCampaign(bad, 12)); }
});
test('IDs are cryptographic alphabet-safe; HTTP validation and escaping preserve boundaries', () => {
  const ids = new Set(Array.from({ length: 500 }, () => randomId())); assert.equal(ids.size, 500);
  for (const id of ids) assert.match(id, /^[A-Za-z0-9_-]{21}$/);
  assert.equal(safeHttpUrl('https://example.invalid/a?b=1'), true);
  for (const url of ['javascript:1', 'file:///tmp/x', 'http://user:pass@example.invalid', {}, null]) assert.equal(safeHttpUrl(url), false);
  assert.equal(escapeHtml('<img src="x">&\''), '&lt;img src=&quot;x&quot;&gt;&amp;&#39;');
});

test('calendlyEmbedUrl accepts Termin-App booking URLs alongside Calendly', () => {
  for (const calendlyEmbedUrl of [
    'https://app.agentur-consulting.de/termine/alexander/ki-mitarbeiter-live-demo',
    'https://app.agentur-consulting.de/termine/alexander/ki-mitarbeiter-live-demo?foo=bar',
    'https://app.agentur-consulting.de/termine/team/vertrieb',
    'https://app.agentur-consulting.de/termine/team/vertrieb/',
    'https://calendly.com/example/meeting',
    'https://foo.calendly.com/bar',
  ]) { const c = campaignFixture(); c.landing.calendlyEmbedUrl = calendlyEmbedUrl; validateCampaign(c, 12); }
  for (const calendlyEmbedUrl of [
    'http://app.agentur-consulting.de/termine/a/b',
    'https://evil.agentur-consulting.de/termine/a/b',
    'https://app.agentur-consulting.de.evil.com/termine/a/b',
    'https://app.agentur-consulting.de/termine/buchung/abc',
    'https://app.agentur-consulting.de/admin',
    'https://app.agentur-consulting.de:8443/termine/a/b',
    'https://user@app.agentur-consulting.de/termine/a/b',
    'https://example.com/termine/a/b',
  ]) { const bad = campaignFixture(); bad.landing.calendlyEmbedUrl = calendlyEmbedUrl; assert.throws(() => validateCampaign(bad, 12)); }
  const bad = campaignFixture(); bad.landing.calendlyEmbedUrl = 'https://example.com/termine/a/b';
  assert.throws(() => validateCampaign(bad, 12), /calendly/i);
  assert.throws(() => validateCampaign(bad, 12), /app\.agentur-consulting\.de/);
});

test('configured DATA_ROOT_DIR is the default mount and rejects directory or symlink escapes', t => {
  const fixture = testDir('configured-root'), root = join(fixture, 'mounted-data'), sibling = root + '-sibling';
  t.after(() => rmSync(fixture, { recursive: true, force: true }));
  mkdirSync(root); mkdirSync(sibling); symlinkSync(sibling, join(root, 'linked-out'));
  const result = spawnSync(process.execPath, ['--import', 'tsx', '--input-type=module', '-e', `
    import assert from 'node:assert/strict';
    import { existsSync, realpathSync } from 'node:fs';
    import { join } from 'node:path';
    const { DEFAULT_DATA_DIR, ensureDataDirectory } = await import(process.argv[1]);
    const root = process.env.DATA_ROOT_DIR;
    assert.equal(DEFAULT_DATA_DIR, root);
    assert.equal(ensureDataDirectory(), realpathSync(root));
    assert.equal(ensureDataDirectory(join(root, 'worker', 'output')), realpathSync(join(root, 'worker', 'output')));
    assert.throws(() => ensureDataDirectory(root + '-sibling/escaped'), /inside DATA_ROOT_DIR/);
    assert.throws(() => ensureDataDirectory(join(root, 'linked-out', 'escaped')), /symlink escapes/);
    assert.equal(existsSync(root + '-sibling/escaped'), false);
  `, new URL('../src/model.ts', import.meta.url).href], { env: { ...process.env, DATA_ROOT_DIR: root }, encoding: 'utf8', timeout: 30_000 });
  assert.equal(result.error, undefined);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(existsSync(join(root, 'worker', 'output')), true);
  assert.equal(existsSync(join(sibling, 'escaped')), false);
});
