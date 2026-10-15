import { readFile, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { Screenshotter, dataDirectory } from '../src/render.js';
import { ensureDataDirectory } from '../src/model.js';

// One navigation per prospect. All later calibration and CLI renders reuse these frozen files.
const data = await dataDirectory(), output = path.join(data, 'calibration');
ensureDataDirectory(output);
const checkpoint = path.join(output, 'captures.json');
if (existsSync(checkpoint)) throw new Error('Calibration capture was already attempted; live prospect revisits require separate authorization');
const screenshotter = new Screenshotter(data, 1);
const captures: Record<string, unknown> = {};
try {
  for (const number of [1, 2]) {
    const reference = JSON.parse(await readFile(path.join(data, `templates/reference/reference-${number}.json`), 'utf8'));
    const filename = path.join(output, `website-${number}.png`);
    captures[`website-${number}`] = { attempted: true, navigationBudget: 1 };
    await writeFile(checkpoint, JSON.stringify(captures, null, 2) + '\n');
    try { captures[`website-${number}`] = await screenshotter.capture(reference.website_0, filename); }
    catch (error) { captures[`website-${number}`] = { error: error instanceof Error ? error.message : 'failed' }; }
    await writeFile(path.join(output, 'captures.json'), JSON.stringify(captures, null, 2) + '\n');
  }
  const draft = JSON.parse(await readFile(path.join(data, 'templates/tciwZz9Kl8bSS12tOOFkg.campaign-draft.json'), 'utf8'));
  for (const number of [3, 4]) {
    captures[`page-${number}`] = { attempted: true };
    await writeFile(checkpoint, JSON.stringify(captures, null, 2) + '\n');
    try { captures[`page-${number}`] = await screenshotter.capture(draft.pages[number - 1].url, path.join(output, `page-${number}.png`)); }
    catch (error) { captures[`page-${number}`] = { error: error instanceof Error ? error.message : 'failed' }; }
    await writeFile(path.join(output, 'captures.json'), JSON.stringify(captures, null, 2) + '\n');
  }
} finally { await screenshotter.close(); }
console.log(JSON.stringify(captures, null, 2));
