import assert from 'node:assert/strict';
import { test } from 'node:test';
import { startConversion } from '../js/generated/browser-conversion.js';

const options = { preset: '720p', codec: 'avc', compression: null, cap: null, maxBytes: 1000 };
const file = new File(['video'], 'sample.mp4');
function worker() {
  return { postMessage(data) { this.input = data; }, terminate() { this.terminated = (this.terminated || 0) + 1; } };
}

test('worker returns progress and completes exactly once', async () => {
  const w = worker(), progress = [];
  const task = startConversion(w, file, options, value => progress.push(value));
  assert.equal(w.input.file, file);
  w.onmessage({ data: { progress: 20 } });
  const result = { buffer: new ArrayBuffer(10), width: 1280, height: 720, duration: 1 };
  w.onmessage({ data: result });
  assert.equal(await task.result, result);
  task.abort();
  assert.deepEqual(progress, [20]);
  assert.equal(w.terminated, 1);
});

test('worker cancellation is immediate and cannot complete late', async () => {
  const w = worker();
  const task = startConversion(w, file, options, () => {});
  const previous = w.onmessage;
  task.abort();
  previous({ data: { buffer: new ArrayBuffer(1), width: 1, height: 1, duration: 1 } });
  await assert.rejects(task.result, { name: 'AbortError' });
  assert.equal(w.terminated, 1);
});

test('stalled worker terminates and reports a useful error', async () => {
  const w = worker();
  const task = startConversion(w, file, options, () => {}, 15, 200);
  await assert.rejects(task.result, /too long/);
  assert.equal(w.terminated, 1);
});

test('worker startup failure terminates the worker', async () => {
  const w = worker();
  w.postMessage = () => { throw new Error('unavailable'); };
  await assert.rejects(startConversion(w, file, options, () => {}).result, /Browser conversion failed/);
  assert.equal(w.terminated, 1);
});

test('invalid worker result fails rather than exposing a corrupt download', async () => {
  const w = worker();
  const task = startConversion(w, file, options, () => {});
  w.onmessage({data: {buffer: new ArrayBuffer(0), width: 1280, height: 720, duration: 1}});
  await assert.rejects(task.result, /invalid video/);
  assert.equal(w.terminated, 1);
});

test('malformed worker message terminates the task', async () => {
  const w = worker();
  const task = startConversion(w, file, options, () => {});
  w.onmessage({data: null});
  await assert.rejects(task.result, /invalid response/);
  assert.equal(w.terminated, 1);
});

test('repeated or regressing progress does not extend idle time', async () => {
  const w = worker(), values = [];
  const task = startConversion(w, file, options, value => values.push(value), 30, 1000);
  w.onmessage({data: {progress: 20}});
  const interval = setInterval(() => w.onmessage?.({data: {progress: 10}}), 5);
  try {
    await assert.rejects(task.result, /too long/);
    assert.deepEqual(values, [20]);
  } finally { clearInterval(interval); }
});
