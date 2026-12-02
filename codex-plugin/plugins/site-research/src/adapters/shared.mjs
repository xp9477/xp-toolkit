const safeText = (value, max = 1000) => typeof value === 'string' ? value.slice(0, max) : '';
const entities = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' };
export function htmlToText(html) {
  return safeText(html, 120000)
    .replace(/<(script|style)\b[^>]*>[\s\S]*?<\/\1\s*>/giu, '')
    .replace(/<\/(p|div|li|pre|blockquote|h[1-6])\s*>|<br\s*\/?>/giu, '\n')
    .replace(/<[^>]*>/gu, '')
    .replace(/&(#x[0-9a-f]+|#\d+|amp|lt|gt|quot|apos|nbsp);/giu, (match, key) => {
      if (!key.startsWith('#')) return entities[key.toLowerCase()] ?? match;
      const n = key[1].toLowerCase() === 'x' ? parseInt(key.slice(2), 16) : parseInt(key.slice(1), 10);
      return n > 0 && n <= 0x10ffff ? String.fromCodePoint(n) : '\ufffd';
    }).trim();
}

export function int(value, fallback, min, max) {
  const n = value === undefined ? fallback : value;
  if (!Number.isInteger(n) || n < min || n > max) throw new Error(`参数须为 ${min}–${max} 的整数`);
  return n;
}
