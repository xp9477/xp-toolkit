import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { fetchInSite } from '../src/policy.mjs';

test('stdio MCP handshake, tool discovery and errors produce only valid JSON-RPC', async () => {
  const child = spawn(process.execPath, [fileURLToPath(new URL('../scripts/mcp-server.mjs', import.meta.url))], { stdio: ['pipe', 'pipe', 'pipe'] });
  let stdout = '', stderr = '';
  child.stdout.on('data', chunk => { stdout += chunk; }); child.stderr.on('data', chunk => { stderr += chunk; });
  const messages = [
    { jsonrpc: '2.0', id: 0, method: 'tools/list' },
    { jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'test', version: '1' } } },
    { jsonrpc: '2.0', method: 'notifications/initialized' },
    { jsonrpc: '2.0', id: 2, method: 'tools/list' },
    { jsonrpc: '2.0', id: 3, method: 'tools/call', params: { name: 'research_sites', arguments: {} } },
    { jsonrpc: '2.0', id: 4, method: 'tools/call', params: { name: 'research_read', arguments: { topic: 'https://evil.test/t/1' } } },
    { jsonrpc: '2.0', id: 5, method: 'unknown' },
  ];
  child.stdin.end(messages.map(value => JSON.stringify(value)).join('\n') + '\nnot-json\n');
  const code = await new Promise((resolve, reject) => { child.once('error', reject); child.once('close', resolve); });
  assert.equal(code, 0); assert.equal(stderr, '');
  const responses = stdout.trim().split('\n').map(line => JSON.parse(line));
  assert.equal(responses.length, 7);
  assert.equal(responses[0].error.code, -32002);
  assert.equal(responses[1].result.protocolVersion, '2025-06-18');
  assert.equal(responses[2].result.tools.length, 8);
  const search = responses[2].result.tools.find(tool => tool.name === 'research_search');
  const read = responses[2].result.tools.find(tool => tool.name === 'research_read');
  assert.deepEqual(search.inputSchema.properties.site.enum, ['linuxdo', 'appstorrent']);
  assert.equal(read.inputSchema.properties.limit.default, undefined);
  const { sites } = JSON.parse(responses[3].result.content[0].text);
  assert.deepEqual(sites.map(site => site.transport), ['dedicated-browser', 'public-http']);
  assert.deepEqual(sites[1].capabilities, ['search', 'read']);
  assert.equal(responses[4].result.isError, true);
  assert.equal(responses[5].error.code, -32601);
  assert.equal(responses[6].error.code, -32700);
});
test('stdio uses anonymous Appstorrent search and detail without requiring a browser service', async () => {
  const origin = 'https://appstorrent.ru';
  const ref = origin + '/12-example.html';
  const searchPage = `<span class="catnewscount">1</span><div id="dle-content"><form id="fullsearch"></form>
    <article class="list-item"><span class="body-2"><a href="${ref}">Software Example</a></span></article></div>`;
  const detailPage = `<link rel="canonical" href="${ref}"><h1 itemprop="name">Software Example</h1>
    <div class="cover-hero-body__desc"><p>Find copies made yesterday.</p></div>`;
  const preload = `globalThis.fetch = async (url, options) => {
    if (options.method !== 'GET' || options.credentials !== 'omit') throw Error('Expected anonymous GET');
    const target = new URL(url);
    if (target.origin !== ${JSON.stringify(origin)}) throw Error('Unexpected site');
    const body = target.href === ${JSON.stringify(ref)} ? ${JSON.stringify(detailPage)} :
      target.searchParams.get('story') === 'clipboard' && target.searchParams.get('titleonly') === '0'
        ? ${JSON.stringify(searchPage)} : null;
    return new Response(body, { status: body ? 200 : 404, headers: { 'content-type': 'text/html' } });
  };`;
  const child = spawn(process.execPath, ['--import', 'data:text/javascript,' + encodeURIComponent(preload),
    fileURLToPath(new URL('../scripts/mcp-server.mjs', import.meta.url))], {
    stdio: ['pipe', 'pipe', 'pipe'], env: { ...process.env, XP_RESEARCH_STATE_DIR: 'browser-service-must-not-start' },
  });
  let stdout = '', stderr = '';
  child.stdout.on('data', chunk => { stdout += chunk; });
  child.stderr.on('data', chunk => { stderr += chunk; });
  const messages = [
    { id: 1, method: 'initialize' },
    { id: 2, method: 'tools/call', params: { name: 'research_search', arguments: { site: 'appstorrent', query: 'clipboard' } } },
    { id: 3, method: 'tools/call', params: { name: 'research_read', arguments: { ref } } },
    { id: 4, method: 'tools/call', params: { name: 'research_read', arguments: { ref, topic: '12' } } },
    { id: 5, method: 'tools/call', params: { name: 'research_account', arguments: { site: 'appstorrent' } } },
    { id: 6, method: 'tools/call', params: { name: 'research_search', arguments: { site: 'appstorrent', query: 'AI' } } },
  ];
  child.stdin.end(messages.map(message => JSON.stringify({ jsonrpc: '2.0', ...message })).join('\n') + '\n');
  const code = await new Promise((resolve, reject) => { child.once('error', reject); child.once('close', resolve); });
  assert.equal(code, 0);
  assert.equal(stderr, '');
  const [, search, detail, invalidRead, invalidOperation, shortQuery] = stdout.trim().split('\n').map(line => JSON.parse(line).result);
  assert.equal(search.isError, false);
  assert.deepEqual(JSON.parse(search.content[0].text).data.items, [{ title: 'Software Example', url: ref }]);
  assert.equal(detail.isError, false);
  assert.equal(JSON.parse(detail.content[0].text).data.description, 'Find copies made yesterday.');
  assert.match(invalidRead.content[0].text, /INVALID_ARGUMENTS/u);
  assert.match(invalidOperation.content[0].text, /UNSUPPORTED_OPERATION/u);
  assert.match(shortQuery.content[0].text, /至少需要 3 个字符/u);
});

test('in-page GET uses browser credentials, denies redirects and classifies failures', async () => {
  const originalLocation = globalThis.location, originalFetch = globalThis.fetch;
  let options;
  globalThis.location = { origin: 'https://linux.do' };
  try {
    globalThis.fetch = async (_path, init) => { options = init; return new Response(JSON.stringify({ posts: [] }), { headers: { 'content-type': 'application/json' } }); };
    assert.equal((await fetchInSite('/latest.json')).status, 200);
    assert.equal(options.method, 'GET'); assert.equal(options.credentials, 'include'); assert.equal(options.redirect, 'error');
    assert.equal(options.headers.Cookie, undefined);
    globalThis.fetch = async () => new Response('private body', { status: 403 });
    assert.deepEqual(await fetchInSite('/latest.json'), { error: 'HTTP_403', status: 403 });
    globalThis.fetch = async () => new Response('<html>challenge</html>', { headers: { 'content-type': 'text/html' } });
    assert.equal((await fetchInSite('/latest.json')).error, 'BROWSER_VERIFICATION_REQUIRED');
    globalThis.location = { origin: 'https://evil.test' };
    assert.equal((await fetchInSite('/latest.json')).error, 'WRONG_SITE');
  } finally { globalThis.fetch = originalFetch; globalThis.location = originalLocation; }
});
