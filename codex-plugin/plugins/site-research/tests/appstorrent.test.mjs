import test from 'node:test';
import assert from 'node:assert/strict';
import { appstorrent, validateAppstorrentPath } from '../src/adapters/appstorrent.mjs';

const { origin, plan } = appstorrent;
const ref = origin + '/12-example.html';
const card = (path, name) => `<article class="list-item "><div class="icon"></div><span class="body-2"><a href="${path}">${name}</a></span></article>`;
function searchPage(cards, count) {
  return `<h1>Результаты поиска <span id="sync2" class="catnewscount">${count}</span></h1>
    <section><div id="dle-content"><form id="fullsearch"></form>${cards}</div></section>
    <aside>${card('/42-unrelated.html', 'Unrelated')}</aside>`;
}
const detail = `<link rel="canonical" href="${ref}"><h1 itemprop="name">Example &amp; Notes</h1>
  <div class="body-2 blockreadmore cover-hero-body__desc"><p>Clipboard history.</p>
    <div>Search <strong>yesterday’s</strong> copies.</div><script>track()</script><p>Keyboard shortcuts.</p>
  </div><div><span class="body-2 gray">Версия</span> <span class="body-2" itemprop="softwareVersion">1.0</span></div>
  <div><span class="body-2 gray">Архитектура</span> <span class="body-2"><a href="/irrelevant">ARM</a>, x86</span></div>
  <div><span class="body-2 gray">Совместимость</span> <span class="body-2">macOS 13+</span></div>
  <a href="https://cdn.example/file.dmg">Download</a><aside>Unrelated footer.</aside>`;

test('Appstorrent search encodes keywords and only permits the registered GET endpoints', () => {
  const search = plan('search', { query: 'буфер & ?#', page: 2 });
  const url = new URL(validateAppstorrentPath(search.request.path));
  assert.equal(url.searchParams.get('story'), 'буфер & ?#');
  assert.equal(url.searchParams.get('search_start'), '2');
  assert.equal(url.searchParams.get('full_search'), '1');
  assert.equal(url.searchParams.get('titleonly'), '0');
  assert.equal(search.request.site, 'appstorrent');
  const searchPrefix = '/?do=search&subaction=search&full_search=1&titleonly=0&';
  for (const path of ['/login', '/files/12.dmg', '//other.test/12-example.html', '/%2e%2e/12-example.html',
    '/12-example.html?download=1', '/12-example.html#files', '/foo/../12-example.html', '/12-example.html\\',
    searchPrefix + 'story=q&do=login', searchPrefix + 'story=q&extra=1',
    searchPrefix + 'story=%0A', searchPrefix + 'story=q&search_start=101', searchPrefix.replace('titleonly=0','titleonly=1') + 'story=q']) {
    assert.throws(() => validateAppstorrentPath(path), path);
  }
  for (const value of ['https://other.test/12-example.html', 'https://u:p@appstorrent.ru/12-example.html', '//appstorrent.ru/12-example.html', '/12-example.html?x=1']) {
    assert.throws(() => plan('read', { ref: value }));
  }
  assert.throws(() => plan('read', { topic: ref }));
  assert.throws(() => plan('read', { ref, start_post: 1 }));
  assert.throws(() => plan('read', { ref, limit: 1 }));
  assert.throws(() => plan('account', {}));
});

test('Appstorrent validates at least three trimmed Unicode characters before issuing a search', () => {
  const path = plan('search', { query: '  剪贴板  ' }).request.path;
  assert.equal(new URL(validateAppstorrentPath(path)).searchParams.get('story'), '剪贴板');
  for (const query of ['  ', 'ab', '  剪贴  ', '🎵音']) {
    assert.throws(() => plan('search', { query }), { message: 'APPSTORRENT_QUERY_TOO_SHORT' });
    assert.throws(() => validateAppstorrentPath(path.replace(/story=[^&]+/u, 'story=' + encodeURIComponent(query))), { message: 'APPSTORRENT_QUERY_TOO_SHORT' });
  }
});

test('Appstorrent projects only search cards and continues through the local window before the next upstream page', () => {
  const cards = card('/12-example.html', 'Example &amp; Notes') + card('/13-another.html', 'Another')
    + card('/files/file.dmg', 'Download') + card('https://evil.test/10-other.html', 'External');
  const html = searchPage(cards, 2);
  const first = plan('search', { query: 'clipboard', limit: 1 }).project(html);
  assert.deepEqual(first.items, [{ title: 'Example & Notes', url: ref }]);
  assert.deepEqual(first.next, { page: 1, offset: 1 });
  const last = plan('search', { query: 'clipboard', limit: 1, ...first.next }).project(html);
  assert.deepEqual(last.items.map(item => item.title), ['Another']);
  assert.equal(last.next, null);
  const fullPage = Array.from({ length: 48 }, (_, i) => card(`/${i + 1}-example.html`, `Item ${i + 1}`)).join('');
  const pageEnd = plan('search', { query: 'clipboard', offset: 40 }).project(searchPage(fullPage, 50));
  assert.deepEqual(pageEnd.next, { page: 2, offset: 0 });
  const final = plan('search', { query: 'clipboard', ...pageEnd.next }).project(searchPage(cards, 50));
  assert.deepEqual(final.next, { page: 3, offset: 0 });
  assert.equal(plan('search', { query: 'clipboard', ...final.next }).project(searchPage('<p>поиск по сайту не дал никаких результатов</p>', 0)).next, null);
});

test('Appstorrent distinguishes a genuine empty search from a verification page or changed template', () => {
  const { project } = plan('search', { query: '剪贴板' });
  assert.deepEqual(project(searchPage('<p>К сожалению, поиск по сайту не дал никаких результатов.</p>', 0)).items, []);
  for (const html of [undefined, '<html>captcha</html>', searchPage('', 0), searchPage('<a href="/12-example.html">New card</a>', 1)]) {
    assert.throws(() => project(html));
  }
});

test('Appstorrent reads original feature descriptions and labeled requirements, excludes unrelated panels', () => {
  const { project, request } = plan('read', { ref });
  assert.equal(validateAppstorrentPath(request.path), ref);
  assert.deepEqual(project(detail), { title: 'Example & Notes', url: ref, version: '1.0', architecture: 'ARM, x86', compatibility: 'macOS 13+',
    description: 'Clipboard history.\nSearch yesterday’s copies.\nKeyboard shortcuts.', description_truncated: false });
  const long = project(detail.replace('Clipboard history.', 'a'.repeat(14000)));
  assert.equal(long.description.length, 12000);
  assert.equal(long.description_truncated, true);
  assert.throws(() => project(detail.replace(ref, origin + '/99-other.html')));
  assert.throws(() => project('<h1>please verify</h1>'));
});
