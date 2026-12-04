import { acquireAmazonSlot } from '../src/amazon.js';

const [dataDir, intervalRaw, countRaw] = process.argv.slice(2);
const intervalMs = Number(intervalRaw), count = Number(countRaw);
if (!dataDir || !Number.isSafeInteger(intervalMs) || !Number.isSafeInteger(count)) throw new Error('Usage: amazon-slot-child <dataDir> <intervalMs> <count>');
const started: number[] = [];
for (let i = 0; i < count; i++) {
  await acquireAmazonSlot(dataDir, intervalMs);
  started.push(Date.now());
}
console.log(JSON.stringify(started));
