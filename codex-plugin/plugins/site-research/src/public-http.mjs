import { setTimeout as delay } from 'node:timers/promises';
import { getSite } from './adapters/index.mjs';
import { MAX_BYTES } from './policy.mjs';

function retryAt(header, now) {
  if (/^\d+$/u.test(header)) {
    const until = now + Number(header) * 1000;
    return Number.isSafeInteger(until) ? until : now + 60000;
  }
  const date = header?.endsWith(' GMT') ? Date.parse(header) : NaN;
  return Number.isFinite(date) ? date : now + 60000;
}

export function createPublicTransport({ fetchImpl = fetch, minInterval = 1000, timeoutMs = 18000 } = {}) {
  let tail = Promise.resolve();
  let pending = 0;
  let nextStart = 0;
  const cooldowns = new Map();

  async function read(site, url, deadline) {
    if (Date.now() < cooldowns.get(site)) return { error: 'HTTP_429' };
    let response;
    try {
      deadline.throwIfAborted();
      const wait = nextStart - Date.now();
      if (wait > 0) await delay(wait, undefined, { signal: deadline });
      nextStart = Date.now() + minInterval;
      response = await fetchImpl(url, {
        method: 'GET', credentials: 'omit', redirect: 'manual',
        headers: { Accept: 'text/html' }, signal: deadline,
      });
      if (response.status === 429) {
        cooldowns.set(site, retryAt(response.headers.get('retry-after'), Date.now()));
      }
      if (response.status >= 300 && response.status < 400) return { error: 'PUBLIC_REDIRECT_DENIED' };
      if (!response.ok) return { error: `HTTP_${response.status}` };
      const mime = response.headers.get('content-type')?.split(';')[0].trim().toLowerCase();
      if (mime !== 'text/html' || /^\s*attachment\b/iu.test(response.headers.get('content-disposition') ?? '')) {
        return { error: 'PUBLIC_EXPECTED_HTML' };
      }
      if (!response.body) return { error: 'INVALID_SITE_RESPONSE' };
      if (Number(response.headers.get('content-length')) > MAX_BYTES) return { error: 'RESPONSE_TOO_LARGE' };

      // fetch yields decoded bytes, so this also bounds compressed and chunked responses.
      let size = 0;
      const chunks = [];
      for await (const chunk of response.body) {
        size += chunk.byteLength;
        if (size > MAX_BYTES) return { error: 'RESPONSE_TOO_LARGE' };
        chunks.push(chunk);
      }
      return { data: Buffer.concat(chunks, size).toString('utf8') };
    } catch {
      return { error: deadline.aborted ? 'PUBLIC_REQUEST_TIMEOUT' : 'PUBLIC_NETWORK_FAILED' };
    } finally {
      if (response?.body && !response.body.locked) await response.body.cancel().catch(() => {});
    }
  }

  async function request(task) {
    let adapter;
    try { adapter = getSite(task?.site); }
    catch { return { error: 'UNSUPPORTED_SITE' }; }
    if (adapter.transport !== 'public-http') return { error: 'UNSUPPORTED_SITE' };
    let url;
    try { url = adapter.validatePath(task.path); }
    catch { return { error: 'INVALID_PATH' }; }
    if (pending >= 16) return { error: 'QUEUE_FULL' };
    const deadline = AbortSignal.timeout(timeoutMs);
    pending++;
    const result = tail.then(() => read(adapter.id, url, deadline));
    tail = result.catch(() => {}).finally(() => { pending--; });
    return result;
  }

  return { request };
}
