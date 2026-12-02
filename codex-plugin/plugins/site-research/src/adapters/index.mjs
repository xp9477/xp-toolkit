import { linuxdo } from './linuxdo.mjs';
import { appstorrent } from './appstorrent.mjs';

const sites = new Map([linuxdo, appstorrent].map(site => [site.id, site]));

export function listSites() {
  return [...sites.values()].map(({ plan: _plan, validatePath: _validatePath, ...metadata }) => metadata);
}

export function getSite(id = 'linuxdo') {
  if (!sites.has(id)) throw new Error('UNSUPPORTED_SITE');
  return sites.get(id);
}

export function siteForReference(ref) {
  if (typeof ref !== 'string' || !URL.canParse(ref)) return getSite();
  const { origin } = new URL(ref);
  const site = [...sites.values()].find(candidate => candidate.origin === origin);
  if (!site) throw new Error('UNSUPPORTED_SITE');
  return site;
}
