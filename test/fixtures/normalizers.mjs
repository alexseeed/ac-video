// Called in an empty environment inside an OS network sandbox.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';
import { createConnection } from 'node:net';
import vm from 'node:vm';

// macOS Foundation may inject this locale marker after env -i.
delete process.env.__CF_USER_TEXT_ENCODING;
assert.deepEqual(Object.keys(process.env), ['TMPDIR']);
await new Promise((resolve, reject) => {
  // Loopback only; EPERM proves the OS block is active before recipient execution.
  const socket = createConnection({ host: '127.0.0.1', port: 9 });
  socket.once('connect', () => { socket.destroy(); reject(new Error('compat_network_not_blocked')); });
  socket.once('error', error => { error.code === 'EPERM' ? resolve() : reject(error); });
});
globalThis.fetch = () => { throw new Error('compat_network_disabled'); };
const payloads = JSON.parse(readFileSync(process.argv[2], 'utf8'));
// parse.ts has only the built-in node:crypto import, and no config/settings loader.
const { pitchlaneViewerEventFromPayload } = await import(pathToFileURL(process.argv[3]));
const codes = JSON.parse(readFileSync(process.argv[4], 'utf8'));
const results = {};
for (const [trigger, payload] of Object.entries(payloads)) {
  const mode = trigger === 'VIDEO_FINISHED' ? 'finished' : 'viewed';
  const context = vm.createContext({ $input: { first: () => ({ json: { body: payload } }) } }, {
    codeGeneration: { strings: false, wasm: false },
  });
  // Exact existing jsCode, wrapped only because n8n Code nodes use a function body.
  const script = new vm.Script(`(function () {\n${codes[mode]}\n})()`, { filename: `n8n-normalize-${mode}` });
  results[trigger] = {
    cockpit: pitchlaneViewerEventFromPayload(payload, '2026-10-15T10:00:00.000Z'),
    n8n: script.runInContext(context, { timeout: 1000 })[0].json,
  };
}
process.stdout.write(JSON.stringify(results));
