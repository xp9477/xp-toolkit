import test from 'node:test';
import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import { createPublicTransport } from '../src/public-http.mjs';
import { MAX_BYTES } from '../src/policy.mjs';

const item = { site: 'appstorrent', path: '/3299-clipboard-manager-pastepal.html' };
const htmlHeaders = { 'Content-Type': 'text/html; charset=UTF-8' };

test('public requests validate the target before fetching and only send an anonymous GET', async () => {
  const calls = [];
  const html = '<h1>Программа 中文</h1>';
  const transport = createPublicTransport({ fetchImpl: async (url, options) => {
    calls.push({ url, options });
    return new Response(html, { headers: htmlHeaders });
  } });
  for (const site of [undefined, 'linuxdo', 'unknown-site']) {
    assert.deepEqual(await transport.request({ site, path: item.path }), { error: 'UNSUPPORTED_SITE' });
  }
  for (const task of [
    { ...item, path: '//other.invalid/42-app.html' },
    { ...item, path: 'https://other.invalid/42-app.html' },
    { ...item, path: '/engine/download.php?id=42' },
    { ...item, path: '/uploads/app.dmg' },
  ]) {
    assert.ok((await transport.request(task)).error);
  }
  assert.equal(calls.length, 0);
  assert.deepEqual(await transport.request(item), { data: html });
  assert.equal(calls.length, 1);
  const [{ url, options }] = calls;
  assert.equal(String(url), 'https://appstorrent.ru' + item.path);
  assert.equal(options.method, 'GET');
  assert.equal(options.credentials, 'omit');
  assert.equal(options.redirect, 'manual');
  assert.deepEqual(options.headers, { Accept: 'text/html' });
});

test('public reads reject redirects, downloads, and missing or unexpected media types', async () => {
  for (const [response, error] of [
    [Response.redirect('https://other.invalid/disk.dmg'), 'PUBLIC_REDIRECT_DENIED'],
    [new Response('private', { status: 403 }), 'HTTP_403'],
    [new Response('binary', { headers: { 'Content-Type': 'application/octet-stream' } }), 'PUBLIC_EXPECTED_HTML'],
    [new Response(null, { status: 200 }), 'PUBLIC_EXPECTED_HTML'],
    [new Response('download', { headers: { ...htmlHeaders, 'Content-Disposition': 'attachment; filename=app' } }), 'PUBLIC_EXPECTED_HTML'],
  ]) {
    let calls = 0;
    const transport = createPublicTransport({ fetchImpl: async () => { calls++; return response; } });
    assert.deepEqual(await transport.request(item), { error });
    assert.equal(calls, 1);
  }
});

test('public reads bound declared and streamed sizes and release the upstream body', async () => {
  for (const declared of [true, false]) {
    let cancelled = false;
    const stream = new ReadableStream({
      start(controller) {
        if (!declared) {
          controller.enqueue(new Uint8Array(MAX_BYTES));
          controller.enqueue(Uint8Array.of(1));
        }
      },
      cancel() { cancelled = true; },
    });
    const headers = { ...htmlHeaders };
    if (declared) headers['Content-Length'] = String(MAX_BYTES + 1);
    const transport = createPublicTransport({ fetchImpl: async () => new Response(stream, { headers }) });
    assert.deepEqual(await transport.request(item), { error: 'RESPONSE_TOO_LARGE' });
    assert.equal(cancelled, true);
  }
});

test('public requests serialize starts, and a 429 stops queued requests without retrying', async () => {
  const starts = [];
  const transport = createPublicTransport({ minInterval: 30, fetchImpl: async () => {
    starts.push(Date.now());
    if (starts.length === 2) return new Response(null, { status: 429, headers: { 'Retry-After': '30' } });
    return new Response('ok', { headers: htmlHeaders });
  } });
  const results = await Promise.all([transport.request(item), transport.request(item), transport.request(item)]);
  assert.deepEqual(results, [{ data: 'ok' }, { error: 'HTTP_429' }, { error: 'HTTP_429' }]);
  assert.equal(starts.length, 2);
  assert.ok(starts[1] - starts[0] >= 25);
});

test('a malformed Retry-After still holds subsequent public requests', async () => {
  let calls = 0;
  const transport = createPublicTransport({ minInterval: 0, fetchImpl: async () => {
    calls++;
    return new Response(null, { status: 429, headers: { 'Retry-After': '-1' } });
  } });
  assert.deepEqual(await transport.request(item), { error: 'HTTP_429' });
  assert.deepEqual(await transport.request(item), { error: 'HTTP_429' });
  assert.equal(calls, 1);
});

test('public reads apply the deadline through response body consumption', async () => {
  const transport = createPublicTransport({ timeoutMs: 20, fetchImpl: async (_url, { signal }) => {
    const stream = new ReadableStream({
      start(controller) {
        signal.addEventListener('abort', () => controller.error(signal.reason), { once: true });
      },
    });
    return new Response(stream, { headers: htmlHeaders });
  } });
  // A synthetic response, unlike an in-flight network socket, does not hold the event loop open.
  const [result] = await Promise.all([transport.request(item), delay(40)]);
  assert.deepEqual(result, { error: 'PUBLIC_REQUEST_TIMEOUT' });
});
