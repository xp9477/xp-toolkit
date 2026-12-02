import { htmlToText, int } from './shared.mjs';

const origin = 'https://appstorrent.ru';
const detailPath = /^\/[1-9]\d{0,11}-[a-z0-9][a-z0-9_-]{0,240}\.html$/iu;
const descriptionLimit = 12000;

function searchQuery(value) {
  if (typeof value !== 'string' || value.length > 500 || /[\u0000-\u001f\u007f]/u.test(value)) throw new Error('INVALID_QUERY');
  const query = value.trim();
  if ([...query].length < 3) throw new Error('APPSTORRENT_QUERY_TOO_SHORT');
  return query;
}

function detailRef(ref) {
  if (typeof ref !== 'string') throw new Error('INVALID_ITEM_URL');
  const path = ref.startsWith(origin + '/') ? ref.slice(origin.length) : ref;
  if (!detailPath.test(path) || /\s/u.test(path)) throw new Error('INVALID_ITEM_URL');
  return path;
}

export function validateAppstorrentPath(path) {
  if (typeof path !== 'string' || /[#\\\u0000-\u0020]/u.test(path)) throw new Error('INVALID_PATH');
  if (detailPath.test(path)) return origin + path;
  if (!path.startsWith('/?')) throw new Error('ENDPOINT_NOT_ALLOWED');
  const params = new URLSearchParams(path.slice(2));
  const page = params.get('search_start');
  if (params.size !== (page === null ? 5 : 6) || params.get('do') !== 'search'
    || params.get('subaction') !== 'search' || params.get('full_search') !== '1'
    || params.get('titleonly') !== '0'
    || (page !== null && !/^(?:[1-9]\d?|100)$/u.test(page))) throw new Error('INVALID_QUERY');
  searchQuery(params.get('story'));
  return origin + path;
}

function markup(data) {
  if (typeof data !== 'string') throw new Error('INVALID_SITE_RESPONSE');
  return data.replace(/<!--[\s\S]*?-->|<(script|style)\b[^>]*>[\s\S]*?<\/\1\s*>/giu, '');
}

// Keep extraction inside the selected div even when descriptions contain nested divs.
function divContents(html, opening) {
  const match = opening.exec(html);
  if (!match) return null;
  const start = match.index + match[0].length;
  const tags = /<(\/?)div\b[^>]*>/giu;
  tags.lastIndex = start;
  let depth = 1;
  for (let tag; (tag = tags.exec(html));) {
    depth += tag[1] ? -1 : 1;
    if (depth === 0) return html.slice(start, tag.index);
  }
  return null;
}

function searchResults(raw, query, page, offset, limit) {
  const html = markup(raw);
  const count = html.match(/<span\b[^>]*\bclass=["'][^"']*\bcatnewscount\b[^"']*["'][^>]*>\s*(\d+)\s*<\/span>/iu);
  const list = divContents(html, /<div\b[^>]*\bid=["']dle-content["'][^>]*>/iu);
  if (!count || !list || !/<form\b[^>]*\bid=["']fullsearch["']/iu.test(list)) throw new Error('INVALID_SEARCH_RESPONSE');

  const rows = [];
  const seen = new Set();
  const cards = [...list.matchAll(/<article\b[^>]*\bclass=["'][^"']*\blist-item\b[^"']*["'][^>]*>([\s\S]*?)<\/article>/giu)];
  for (const card of cards) {
    const link = card[1].match(/<span\b[^>]*\bclass=["'][^"']*\bbody-2\b[^"']*["'][^>]*>\s*<a\b[^>]*\bhref=["']([^"']+)["'][^>]*>([\s\S]*?)<\/a>/iu);
    if (!link) continue;
    let path;
    try { path = detailRef(link[1]); } catch { continue; }
    const title = htmlToText(link[2]).slice(0, 400);
    if (!title || seen.has(path)) continue;
    seen.add(path);
    rows.push({ title, url: origin + path });
  }
  const total = Number(count[1]);
  if (!rows.length && (total > 0 || !/поиск по сайту не дал никаких результатов/iu.test(list))) throw new Error('INVALID_SEARCH_RESPONSE');
  const items = rows.slice(offset, offset + limit);
  let next = null;
  if (offset + limit < rows.length) next = { page, offset: offset + limit };
  // The site reports a total but omits page-size and next links. A short final page can
  // offer one extra probe; the next page’s explicit empty-result screen terminates it.
  else if (page < 100 && cards.length && page * cards.length < total) next = { page: page + 1, offset: 0 };
  return { query, page, offset, total, items, next };
}

function itemDetail(raw, path) {
  const html = markup(raw);
  const canonical = html.match(/<link\b(?=[^>]*\brel=["']canonical["'])[^>]*\bhref=["']([^"']+)["'][^>]*>/iu)?.[1];
  const title = htmlToText(html.match(/<h1\b[^>]*\bitemprop=["']name["'][^>]*>([\s\S]*?)<\/h1>/iu)?.[1]);
  const body = divContents(html, /<div\b[^>]*\bclass=["'][^"']*\bcover-hero-body__desc\b[^"']*["'][^>]*>/iu);
  if (canonical !== origin + path || !title || body === null) throw new Error('INVALID_ITEM_RESPONSE');
  const description = htmlToText(body).split('\n').map(line => line.trim()).filter(Boolean).join('\n');
  if (!description) throw new Error('INVALID_ITEM_RESPONSE');

  const labels = new Map([['Версия', 'version'], ['Совместимость', 'compatibility'], ['Архитектура', 'architecture']]);
  const fields = {};
  for (const pair of html.matchAll(/<span\b[^>]*\bclass=["']body-2 gray["'][^>]*>([^<]*)<\/span>\s*<span\b[^>]*\bclass=["']body-2["'][^>]*>([\s\S]*?)<\/span>/giu)) {
    const key = labels.get(pair[1].trim());
    if (key && !fields[key]) fields[key] = htmlToText(pair[2]).slice(0, 300);
  }
  return { title: title.slice(0, 400), url: origin + path, ...fields,
    description: description.slice(0, descriptionLimit), description_truncated: body.length > 120000 || description.length > descriptionLimit };
}

function plan(operation, args) {
  let path, project;
  if (operation === 'search') {
    const query = searchQuery(args.query);
    const page = int(args.page, 1, 1, 100);
    const offset = int(args.offset, 0, 0, 100000);
    const limit = int(args.limit, 10, 1, 20);
    // The advanced form's article search indexes descriptions as well as application names.
    const params = new URLSearchParams({ do: 'search', subaction: 'search', full_search: '1', titleonly: '0', story: query });
    if (page > 1) params.set('search_start', String(page));
    path = '/?' + params.toString();
    project = html => searchResults(html, query, page, offset, limit);
  } else if (operation === 'read') {
    if (args.topic !== undefined || args.start_post !== undefined || args.limit !== undefined) throw new Error('INVALID_ARGUMENTS');
    path = detailRef(args.ref);
    project = html => itemDetail(html, path);
  } else throw new Error('UNSUPPORTED_OPERATION');
  validateAppstorrentPath(path);
  return { request: { site: 'appstorrent', path }, project };
}

export const appstorrent = { id: 'appstorrent', name: 'Appstorrent', origin, auth: 'none', transport: 'public-http',
  capabilities: ['search', 'read'], read_only: true, validatePath: validateAppstorrentPath, plan };
