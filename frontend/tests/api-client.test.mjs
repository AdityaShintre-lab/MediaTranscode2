import assert from 'node:assert/strict';
import { test } from 'node:test';
import { requestJson } from '../js/generated/api-client.js';

test('parse a successful JSON response', async t => {
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(url, 'https://example.test/api/jobs');
    assert.equal(init.headers['X-Owner-Key'], 'owner');
    return Response.json([{ id: '1' }]);
  });
  assert.deepEqual(await requestJson('https://example.test', '/api/jobs', { headers: { 'X-Owner-Key': 'owner' } }), [{ id: '1' }]);
});

test('preserve API errors and reject HTML responses', async t => {
  const mock = t.mock.method(globalThis, 'fetch', async () => Response.json({ error: 'Queue full' }, { status: 429 }));
  await assert.rejects(requestJson('', '/api/jobs'), /Queue full/);
  mock.mock.mockImplementation(async () => new Response('<html>offline</html>', { status: 503 }));
  await assert.rejects(requestJson('', '/api/jobs'), /starting up or busy/);
  mock.mock.mockImplementation(async () => new Response('{not-json', { headers: { 'Content-Type': 'application/json' } }));
  await assert.rejects(requestJson('', '/api/jobs'), /unreadable response/);
});

test('stop waiting when the request deadline expires', async t => {
  t.mock.method(globalThis, 'fetch', async (_url, { signal }) => new Promise((_resolve, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), { once: true });
  }));
  await assert.rejects(requestJson('', '/api/jobs', {}, 10), /too long/);
});

test('preserve cancellation and distinguish a lost connection', async t => {
  const controller = new AbortController();
  const mock = t.mock.method(globalThis, 'fetch', async (_url, { signal }) => new Promise((_resolve, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), { once: true });
  }));
  const request = requestJson('', '/api/jobs', { signal: controller.signal });
  controller.abort();
  await assert.rejects(request, { name: 'AbortError' });
  mock.mock.mockImplementation(async () => { throw new TypeError('Network failed'); });
  await assert.rejects(requestJson('', '/api/jobs'), /Could not reach/);
});

test('provider throttling is retryable with Retry-After, app limits are not', async t => {
  const mock = t.mock.method(globalThis, 'fetch', async () => new Response('provider busy', {status: 429, headers: {'Retry-After': '7'}}));
  await assert.rejects(requestJson('', '/api/jobs'), {status: 429, retryable: true, retryAfterMs: 7000});
  mock.mock.mockImplementation(async () => Response.json({error: 'Queue full'}, {status: 429, headers: {'Retry-After': '7'}}));
  await assert.rejects(requestJson('', '/api/jobs'), {status: 429, retryable: false, message: 'Queue full'});
});
