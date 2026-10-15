import { readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { dataDirectory, loadCampaign } from '../src/render.js';

const data = await dataDirectory(), id = 'tciwZz9Kl8bSS12tOOFkg';
const draft = JSON.parse(await readFile(path.join(data, `templates/${id}.campaign-draft.json`), 'utf8'));
const measurements = JSON.parse(await readFile(path.join(data, 'calibration/scroll-measurements.json'), 'utf8'));
function movements(start: number, end: number): [number, number, number][] {
  // shortcut: interpolate the native 4Hz screen samples with smoothstep; recover gesture easing only from higher-rate source captures.
  let offset = 0;
  const moves: [number, number, number][] = [];
  for (const row of measurements.reference2Independent as {time: number; offsetPx: number}[]) {
    if (row.time < start || row.time >= end) continue;
    // Eight-pixel registration resolution makes changes below 24px indistinguishable from content drift.
    const next = Math.max(offset, row.offsetPx);
    if (next - offset < 24) continue;
    moves.push([Math.max(0, row.time - .25 - start), row.time - start, next - offset]);
    offset = next;
  }
  return moves;
}
const bounds = [0, 420 / 24, 697 / 24, 1044 / 24, 2097 / 24, 2661 / 24];
const campaign = {
  id, name: draft.name, domain: 'video.agentur-consulting.de', baseVideo: 'base.mp4',
  output: { width: 1920, height: 1080, fps: 24 },
  bubble: { corner: 'bottom-right', diameterPct: 15.625, marginPct: 3.125, shadowBlurPx: 8, shadowOpacity: .25 },
  pages: [
    { start: bounds[0], end: bounds[1], type: 'website', variable: 'website_0', label: 'Page 1: Company Website', scroll: movements(bounds[0], bounds[1]) },
    { start: bounds[1], end: bounds[2], type: 'image', src: 'page2.png', scroll: [] },
    { start: bounds[2], end: bounds[3], type: 'image', src: 'page3.png', scroll: [] },
    { start: bounds[3], end: bounds[4], type: 'image', src: 'page4.png', scroll: [] },
    { start: bounds[4], end: bounds[5], type: 'website', variable: 'website_4', label: 'Page 5: Company Website', scroll: movements(bounds[4], bounds[5]) },
  ],
  leadSchemaMapping: draft.leadSchemaMapping,
  landing: {
    title: 'Video für {{first_name}}', text: '', ctaLabel: 'Termin buchen',
    ctaUrl: draft.landing.calendlyEmbedUrl, calendlyEmbedUrl: draft.landing.calendlyEmbedUrl,
    brandColor: draft.landing.backgroundColor, backgroundColor: draft.landing.backgroundColor,
    textColor: draft.landing.textColor, ctaColor: draft.landing.ctaColor,
    ctaTextColor: draft.landing.ctaTextColor, creatorNameColor: draft.landing.creatorNameColor,
    creatorName: 'Agentur Consulting',
    imprintUrl: 'https://www.agentur-consulting.de/impressum', privacyUrl: 'https://www.agentur-consulting.de/datenschutz',
  },
};
const dir = path.join(data, 'campaigns', id);
await writeFile(path.join(dir, 'campaign.json'), JSON.stringify(campaign, null, 2) + '\n');
const loaded = await loadCampaign(dir);
console.log(JSON.stringify({id, durationSec:loaded.durationSec, fps:campaign.output.fps, frames:2661, movements:campaign.pages.map(page=>page.scroll.length)}));
