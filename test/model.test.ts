import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { deriveSchema, escapeHtml, randomId, safeHttpUrl, validateCampaign } from '../src/model.js';
import { campaignFixture } from './helpers.js';

test('campaign schema matches research fixture exactly; invalid timeline, asset, URL and CSS rejected', () => {
  const c = campaignFixture(); validateCampaign(c, 12);
  const fixture = JSON.parse(readFileSync(new URL('../../research/pl-schema-tciwZz9Kl8bSS12tOOFkg.json', import.meta.url), 'utf8'));
  assert.deepEqual(deriveSchema(c), fixture.variableSchema);
  for (const mutate of [
    (v: any) => v.pages[0].start = 1, (v: any) => v.pages[1].start = 5,
    (v: any) => v.pages[2].end = 11, (v: any) => v.pages[0].type = 'unknown',
    (v: any) => v.baseVideo = '../base.mp4', (v: any) => v.landing.ctaUrl = 'javascript:alert(1)',
    (v: any) => v.landing.brandColor = 'red;display:none', (v: any) => v.output.width = 1919,
    (v: any) => v.bubble.diameterPct = Infinity, (v: any) => v.titleTemplate = 42, (v: any) => v.pages[0].label = 42,
  ]) { const bad = structuredClone(c); mutate(bad); assert.throws(() => validateCampaign(bad, 12)); }
});
test('IDs are cryptographic alphabet-safe; HTTP validation and escaping preserve boundaries', () => {
  const ids = new Set(Array.from({ length: 500 }, () => randomId())); assert.equal(ids.size, 500);
  for (const id of ids) assert.match(id, /^[A-Za-z0-9_-]{21}$/);
  assert.equal(safeHttpUrl('https://example.invalid/a?b=1'), true);
  for (const url of ['javascript:1', 'file:///tmp/x', 'http://user:pass@example.invalid', {}, null]) assert.equal(safeHttpUrl(url), false);
  assert.equal(escapeHtml('<img src="x">&\''), '&lt;img src=&quot;x&quot;&gt;&amp;&#39;');
});
