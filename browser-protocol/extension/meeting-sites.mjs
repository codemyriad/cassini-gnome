export function siteKey(value) {
  try {
    const url = new URL(value);
    if (/^https?:$/.test(url.protocol) && !url.username && !url.password)
      return url.protocol + '//' + url.hostname;
  } catch {}
  return null;
}

export function meetingSite(value, builtins, enabled) {
  const key = siteKey(value);
  if (!key) return null;
  const {protocol, hostname, pathname} = new URL(value);
  if (protocol === 'https:') for (const site of builtins) {
    for (const pattern of site.matches) {
      const [, host, path] = /^https:\/\/([^/]+)(.*)$/.exec(pattern);
      if (host !== '*' && host !== hostname &&
          !(host.startsWith('*.') && (hostname === host.slice(2) || hostname.endsWith(host.slice(1))))) continue;
      if (new RegExp('^' + path.split('*').map(piece => piece.replaceAll('.', '\\.')).join('.*') + '$').test(pathname))
        return site;
    }
  }
  return enabled.slice(0, 100).some(item => siteKey(item) === key) ? {site:key} : null;
}

export async function registerSites(scripting, builtins, enabled) {
  const patterns = [...new Set([...builtins.flatMap(site => site.matches), ...enabled.map(site => site + '/*')])];
  const registered = await scripting.getRegisteredContentScripts();
  const scripts = [['MAIN', 'page-hook.js'], ['ISOLATED', 'relay.js']].map(([world,file]) => ({
    id:'cassini-' + world.toLowerCase(), world, js:[file], matches:patterns, allFrames:true, runAt:'document_start'
  }));
  const missing = [], changed = [];
  for (const script of scripts) {
    const current = registered.find(entry => entry.id === script.id);
    if (!current) missing.push(script);
    else if (current.matches.length !== patterns.length || patterns.some(pattern => !current.matches.includes(pattern)))
      changed.push(script);
  }
  if (missing.length) await scripting.registerContentScripts(missing);
  if (changed.length) await scripting.updateContentScripts(changed);
}
