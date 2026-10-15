import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { cp, lstat, mkdir, mkdtemp, readFile, readdir, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import ts from 'typescript';
import { createApp } from '../src/server.js';
import { DEFAULT_DATA_DIR, type Campaign } from '../src/model.js';

const fixtures = fileURLToPath(new URL('./fixtures/', import.meta.url));
const triggers = ['VIDEO_RENDERED', 'VIDEO_VIEWED', 'VIDEO_FIRST_VIEWED', 'VIDEO_FINISHED'] as const;
const compatRoot = path.join(DEFAULT_DATA_DIR, 'compat');
await mkdir(compatRoot, { recursive: true });
const runDir = await mkdtemp(path.join(compatRoot, 'run-'));
await mkdir(path.join(runDir, 'tmp'));
const sourceRoots = {
  agency: '/Users/alexanderheeg/Developer/agency-dfy-bound-reply-render-20261015',
  cockpit: '/Users/alexanderheeg/Developer/ac-cockpit-s02-fix2',
};
const sourceFiles = {
  agency: ['src/agency_anreicherung/clay_callback.py', 'src/agency_anreicherung/normalization.py', 'src/agency_anreicherung/clients/clay.py', 'src/agency_anreicherung/clients/instantly.py', 'src/agency_anreicherung/clients/dfy_platform.py', 'deploy/export_warm_pitchlane_rendered_csv.py'],
  cockpit: ['src/server/legacy-ports/pitchlane/parse.ts'],
};

// Copy only the required source files; never traverse local configuration,
// databases, dependencies, secrets or other repository contents.
for (const name of Object.keys(sourceRoots) as (keyof typeof sourceRoots)[]) {
  for (const filename of sourceFiles[name]) {
    const source = path.join(sourceRoots[name], filename);
    const metadata = await lstat(source);
    assert.ok(metadata.isFile() && !metadata.isSymbolicLink(), 'Recipient parser must be a regular source file');
    const destination = path.join(runDir, name, filename);
    await mkdir(path.dirname(destination), { recursive: true });
    await cp(source, destination);
  }
}
const workflowPath = '/Users/alexanderheeg/Developer/n8n-workflows/workflows/YWyGQTmzEcBFnBLN.json';
const workflow = JSON.parse(await readFile(workflowPath, 'utf8'));
const codes: Record<string, string> = {};
for (const mode of ['viewed', 'finished']) {
  const node = workflow.nodes.find((item: any) => item.name === `Code - Normalize ${mode === 'viewed' ? 'Viewed' : 'Finished'}`);
  assert.equal(typeof node?.parameters?.jsCode, 'string', `Missing existing n8n ${mode} normalizer`);
  codes[mode] = node.parameters.jsCode;
}
const codesPath = path.join(runDir, 'n8n-normalizers.json');
await writeFile(codesPath, JSON.stringify(codes, null, 2));
await cp(path.join(fixtures, 'agency-extract.py'), path.join(runDir, 'agency-extract.py'));
await cp(path.join(fixtures, 'agency-export-extract.py'), path.join(runDir, 'agency-export-extract.py'));
await cp(path.join(fixtures, 'normalizers.mjs'), path.join(runDir, 'normalizers.mjs'));

const now = Date.parse('2026-10-15T10:00:00.000Z');
const campaign: Campaign = {
  id: 'fixtureCampaignId00001', name: 'Offline compatibility fixture', domain: 'video.example.invalid', baseVideo: 'base.mp4',
  output: { width: 1920, height: 1080, fps: 30 },
  bubble: { corner: 'bottom-right', diameterPct: 30, marginPct: 4 },
  pages: [
    { start: 0, end: 6, type: 'website', variable: 'website_0', label: 'Page 1: Company Website' },
    { start: 6, end: 12, type: 'website', variable: 'website_4', label: 'Page 5: Company Website' },
  ],
  leadSchemaMapping: { website: 'capture_url', originalUid: 'originalUid' },
  landing: { title: 'Video fuer {{first_name}}', text: '', ctaLabel: 'Termin buchen', ctaUrl: 'https://example.invalid/book', brandColor: '#111827', imprintUrl: 'https://example.invalid/imprint', privacyUrl: 'https://example.invalid/privacy' },
};
const row = JSON.parse(await readFile(path.join(fixtures, 'dfy-import-row.json'), 'utf8'));
const pendingRow = { ...row, email: 'pending@example.invalid', 'E-Mail': 'pending@example.invalid', first_name: 'Grace' };
const options = { dataDir: path.join(runDir, 'server'), publicBaseUrl: 'https://video.example.invalid', apiKeys: ['fixture-compat-api'], workerToken: 'fixture-compat-worker', internalViewToken: 'fixture-compat-internal', previewSecret: 'fixture-compat-preview', now: () => now, dispatch: false };
const app = createApp(options);
const store = app.store;
await new Promise<void>(done => app.server.listen(0, '127.0.0.1', done));
let payloads: Record<string, any>;
let publicList: any;
try {
  store.campaignPut(campaign, 12);
  const imported = store.importVideos(campaign.id, { videos: [row], importId: 'dfy-fixture-export', duplicateIdentifierField: 'email', queueAllVideosForRender: true });
  assert.equal(imported.inserted, 1);
  assert.equal(imported.importId, 'dfy-fixture-export');
  const jobs = store.claim(1);
  assert.equal(jobs.length, 1);
  const job = jobs[0];
  store.complete(job.id, { muxAssetId: 'fixture-asset', playbackId: 'fixture-playback', videoFileUrl: 'https://stream.mux.com/fixture-playback/highest.mp4', backgroundRecordedAt: new Date(now - 1000).toISOString(), durationSec: 12, leaseToken: job.leaseToken });
  const video = store.getVideo(job.shortId);
  assert.ok(video);
  payloads = Object.fromEntries(triggers.map(trigger => [trigger, store.payload(video, trigger, new Date(now).toISOString())]));
  store.importVideos(campaign.id, { videos: [pendingRow], importId: 'dfy-fixture-pending', duplicateIdentifierField: 'email' });
  const response = await fetch(`http://127.0.0.1:${(app.server.address() as { port: number }).port}/api/public/v1/campaigns/${campaign.id}/videos?limit=100&offset=0`, { headers: { 'X-Api-Key': options.apiKeys[0] } });
  assert.equal(response.status, 200);
  publicList = await response.json();
} finally {
  await app.close();
}
payloads.OBSERVED_VIEWED = JSON.parse(await readFile(path.join(fixtures, 'pitchlane-viewed-observed.json'), 'utf8'));
const nativeDirectory = fileURLToPath(new URL('../../research/native-payloads/', import.meta.url));
const nativeNames: string[] = [];
for (const filename of (await readdir(nativeDirectory)).filter(name => name.endsWith('.json')).sort()) {
  const name = `NATIVE_${filename.replace(/\.json$/, '')}`;
  payloads[name] = JSON.parse(await readFile(path.join(nativeDirectory, filename), 'utf8'));
  nativeNames.push(name);
}
const payloadPath = path.join(runDir, 'server-payloads.json');
await writeFile(payloadPath, JSON.stringify(payloads, null, 2));
const publicListPath = path.join(runDir, 'server-public-video-list.json');
const sourceRowsPath = path.join(runDir, 'agency-export-source-rows.json');
await writeFile(publicListPath, JSON.stringify(publicList, null, 2));
await writeFile(sourceRowsPath, JSON.stringify([row, pendingRow].map(source => ({ ...source, firstName: source.first_name })), null, 2));
const sandbox = '/usr/bin/sandbox-exec';
assert.ok(existsSync(sandbox), 'macOS sandbox-exec is required; refusing to run recipient code without an OS network block');
const python = ['/opt/homebrew/bin/python3', '/usr/local/bin/python3', '/usr/bin/python3'].find(existsSync)!;
function isolated(executable: string, args: string[]): any {
  const result = spawnSync(sandbox, ['-p', '(version 1)(allow default)(deny network*)', '/usr/bin/env', '-i', `TMPDIR=${path.join(runDir, 'tmp')}`, executable, ...args], {
    cwd: runDir, env: {}, encoding: 'utf8', timeout: 30_000, maxBuffer: 8 * 1024 * 1024,
  });
  assert.equal(result.error, undefined, result.error?.message);
  assert.equal(result.status, 0, `${path.basename(executable)} isolated extraction failed: ${result.stderr}`);
  return JSON.parse(result.stdout);
}
const agency = isolated(python, ['-I', '-S', '-B', path.join(runDir, 'agency-extract.py'), path.join(runDir, 'agency'), payloadPath]);
const exportSource = path.join(runDir, 'agency/deploy/export_warm_pitchlane_rendered_csv.py');
const agencyExport = isolated(python, ['-I', '-S', '-B', path.join(runDir, 'agency-export-extract.py'), exportSource, publicListPath, sourceRowsPath]);
assert.deepEqual(agencyExport.meta, { count: 2, renderedCount: 1 });
assert.equal(agencyExport.ready.length, 1);
assert.equal(agencyExport.pending.length, 1);
assert.equal(agencyExport.ready[0].email, row.email);
assert.equal(agencyExport.pending[0].email, pendingRow.email);
assert.equal(agencyExport.ready[0].pitchlaneLink, payloads.VIDEO_RENDERED.video.videoUrl);
for (const field of ['pitchlaneVideo', 'Pitchlane Video', 'pitchlane_video']) assert.equal(agencyExport.ready[0][field], payloads.VIDEO_RENDERED.video.thumbnailEmbed);
assert.deepEqual(agencyExport.status_counts, { RENDERED: 1, CREATED: 1 });
const parserPath = path.join(runDir, 'cockpit/src/server/legacy-ports/pitchlane/parse.ts');
const parserSource = ts.createSourceFile(parserPath, await readFile(parserPath, 'utf8'), ts.ScriptTarget.Latest, true);
function checkPureParser(node: ts.Node): void {
  if (ts.isImportDeclaration(node)) assert.equal((node.moduleSpecifier as ts.StringLiteral).text, 'node:crypto', 'Refusing a recipient config/settings import');
  if (ts.isCallExpression(node)) assert.ok(node.expression.kind !== ts.SyntaxKind.ImportKeyword && !(ts.isIdentifier(node.expression) && node.expression.text === 'require'), 'Refusing a dynamic recipient module loader');
  ts.forEachChild(node, checkPureParser);
}
checkPureParser(parserSource);
const normalizers = isolated(process.execPath, ['--no-warnings', '--experimental-strip-types', path.join(runDir, 'normalizers.mjs'), payloadPath, parserPath, codesPath]);

for (const trigger of triggers) {
  const payload = payloads[trigger];
  const video = payload.video;
  const rawVideo = payload.rawVideo ?? video;
  assert.deepEqual(video.originalRow, row, `${trigger}: original import row must remain unchanged`);
  assert.equal(Object.hasOwn(video, 'variables'), false, `${trigger}: lead-schema import must not expose variables`);
  assert.equal(Object.hasOwn(rawVideo, 'variables'), false, `${trigger}: raw lead-schema import must not expose variables`);
  assert.deepEqual(rawVideo._backupVariables, { website_0: row.website_0, website_4: row.website_4 }, `${trigger}: backup contains only campaign schema variables`);
  assert.equal(agency[trigger].email, row.email, `${trigger}: Agency email`);
  assert.equal(agency[trigger].video_url, trigger === 'VIDEO_RENDERED' ? video.videoUrl : '', `${trigger}: Agency extraction follows native media availability`);
  for (const key of ['dfyTag', 'instantly_campaign_id', 'close_lead_id']) {
    assert.equal(agency[trigger].merged[key], row[key], `${trigger}: Agency ${key}`);
  }
  assert.equal(agency[trigger].merged.campaignId, campaign.id);
  assert.equal(agency[trigger].merged.id ?? agency[trigger].merged._id, video.id ?? video._id);
  if (trigger === 'VIDEO_RENDERED') assert.equal(agency[trigger].thumbnail_embed, video.thumbnailEmbed);
  const cockpit = normalizers[trigger].cockpit;
  assert.equal(cockpit.normalizedEmail, null, `${trigger}: DFY PII must not enter Cockpit variables`);
  assert.equal(cockpit.campaignId, campaign.id);
  // Native lifecycle events expose id; native tracking events expose _id.
  assert.equal(cockpit.videoId, video.id ?? null);
  assert.equal(cockpit.campaignName, null);
  assert.equal(cockpit.videoShortId, video.shortId);
  assert.equal(cockpit.trigger, trigger);
  assert.equal(cockpit.occurredAt, new Date(now).toISOString());
  const normalized = normalizers[trigger].n8n;
  assert.equal(normalized.email, '');
  assert.equal(normalized.should_process, false, `${trigger}: DFY import must not trigger n8n CRM writes`);
  assert.equal(normalized.viewer_url, payload.viewerUrl ?? '');
  assert.equal(normalized.source_video_id, video.id ?? video._id);
  assert.equal(normalized.source_trigger, trigger);
  assert.equal(normalized.clay_fields['Company Name'], '');
  assert.equal(normalized.clay_fields.Website, trigger === 'VIDEO_RENDERED' ? '' : row.website_0);
  assert.equal(normalized.clay_fields['Full Name'].trim(), '');
}
assert.equal(agency.DFY_CALLBACK.result.ok, true);
assert.equal(agency.DFY_CALLBACK.result.instantly_action, 'patched_existing');
assert.equal(agency.DFY_CALLBACK.routing_reads, 1, 'DFY callback must validate current customer routing');
assert.deepEqual(agency.DFY_CALLBACK.guards, [{ emails: [row.email], destination_campaign_id: row.instantly_campaign_id, operation: 'add' }]);
assert.equal(agency.DFY_CALLBACK.calls.length, 2, 'DFY callback may only look up and PATCH the existing lead');
assert.deepEqual(agency.DFY_CALLBACK.calls[1], { method: 'PATCH', path: '/api/v2/leads/lead_fixture', body: {
  custom_variables: { ...agency.DFY_CALLBACK.existing_variables, videoUrl: payloads.VIDEO_RENDERED.video.videoUrl, thumbnailEmbed: payloads.VIDEO_RENDERED.video.thumbnailEmbed },
} });
// The observed A2 sample has backup fields but no video.variables or video.id.
// Preserve this evidence instead of presenting inferred aliases as vendor data.
assert.equal(agency.OBSERVED_VIEWED.email, 'person@example.invalid');
assert.equal(normalizers.OBSERVED_VIEWED.n8n.email, 'person@example.invalid');
assert.equal(normalizers.OBSERVED_VIEWED.n8n.viewer_url, payloads.OBSERVED_VIEWED.viewerUrl);
assert.equal(normalizers.OBSERVED_VIEWED.cockpit.normalizedEmail, null);
assert.equal(normalizers.OBSERVED_VIEWED.cockpit.videoId, null);
for (const name of nativeNames) {
  const native = payloads[name]; const parsed = normalizers[name];
  assert.equal(parsed.cockpit.videoId, native.video.id ?? null, `${name}: Cockpit consumes public id, not raw _id`);
  assert.equal(parsed.cockpit.campaignName, null, `${name}: native nested campaignName is not consumed by Cockpit`);
  assert.equal(parsed.cockpit.normalizedEmail, null, `${name}: captures do not have video.variables`);
  assert.equal(parsed.cockpit.campaignId, native.video.campaignId);
  assert.equal(parsed.cockpit.videoShortId, native.video.shortId);
  assert.equal(parsed.cockpit.trigger, native.event);
  assert.equal(parsed.n8n.viewer_url, native.viewerUrl ?? '');
  assert.equal(parsed.n8n.source_video_id, native.video.id ?? native.video._id);
  assert.equal(parsed.n8n.email, native.video._backupVariables?.email ?? '');
  assert.equal(parsed.n8n.should_process, Boolean(native.video._backupVariables?.email));
  assert.equal(agency[name].video_url, native.event === 'VIDEO_RENDERED' ? native.video.videoUrl : '', `${name}: Agency reads actual render media and ignores root viewerUrl`);
}
const sha256 = async (filename: string) => createHash('sha256').update(await readFile(filename)).digest('hex');
const report = {
  ok: true, generatedTriggers: 4, observedSamples: 1, nativeSamples: nativeNames.length, recipientParsers: ['Agency render extraction', 'Agency DFY render callback with mocked HTTP and write guard', 'Agency viewer extraction', 'Agency rendered CSV export', 'Cockpit parser/normalizers', 'n8n Viewed/Finished jsCode'],
  isolation: 'env -i; macOS sandbox-exec deny network*; Python -I -S -B; no config/settings module import',
  runDir, payloadPath, publicListPath, sourceHashes: { agency: await sha256(path.join(runDir, 'agency/src/agency_anreicherung/clay_callback.py')), agencyDfyRouting: await sha256(path.join(runDir, 'agency/src/agency_anreicherung/clients/dfy_platform.py')), agencyLeadPatch: await sha256(path.join(runDir, 'agency/src/agency_anreicherung/clients/instantly.py')), agencyExport: await sha256(exportSource), cockpit: await sha256(parserPath), n8nViewed: createHash('sha256').update(codes.viewed).digest('hex'), n8nFinished: createHash('sha256').update(codes.finished).digest('hex') },
  limits: [
    'Agency regular/viewer extraction prefixes are AST-isolated before DB/provider side effects. The full DFY handler and real routing/lead helpers execute against synthetic HTTP responses and a mocked write guard; no config/settings module is imported.',
    'Cockpit reads public video.id for CREATED/RENDERED and does not consume raw video._id for tracking. It reads campaignName only from the root, so nested native/generated campaignName yields null.',
    'Lead-schema imports omit variables and keep only campaign website schema variables in raw _backupVariables. DFY fields remain in originalRow for Agency; Cockpit receives no DFY email and n8n correctly declines CRM processing.',
    'CREATED/RENDERED use public video plus rawVideo; viewer callbacks use raw video plus root viewerUrl. Rendered public list rows carry media for the CSV exporter.',
    'The CSV export uses the actual local HTTP list response and exact AST-isolated ready/pending loops; settings, HTTP fetching and CSV file I/O are excluded.',
    'Agency viewer extraction reads videoUrl aliases and ignores root viewerUrl; it yields an empty video_url for both native captures and generated viewer events. Agency rendered video URL and thumbnail/DFY extraction remain intact.',
    'Cockpit does not consume media/DFY fields; n8n does not consume thumbnailEmbed/DFY binding. Those remain intact for the actual Agency DFY extractor.',
    'Oktober handler, W5 and private Clay/Zapier configurations are unavailable and cannot be verified offline.',
  ],
  results: { agency, agencyExport, normalizers },
};
await writeFile(path.join(runDir, 'report.json'), JSON.stringify(report, null, 2));
await writeFile(path.join(compatRoot, 'report.json'), JSON.stringify(report, null, 2));
console.log(`compat: PASS — DFY render callback with mocked writes + actual public video list through Agency CSV export + 4 server-generated triggers + ${nativeNames.length} native captures + observed A2 sample through unchanged recipient parsers; DFY PII remains outside backup variables; report ${path.join(compatRoot, 'report.json')}`);
