// Exercise the shipped popup action in a disposable profile. A temporary tab
// grants the loopback host before the scenario opens its document-start tabs.
export async function enableFixtureSite(context, extensionId, url) {
  const {hostname, origin, protocol} = new URL(url);
  if (!['localhost', '127.0.0.1', '[::1]'].includes(hostname)) throw Error('Expected a loopback fixture');
  const target = await context.newPage(), popup = await context.newPage();
  try {
    await target.route(origin + '/cassini-enable', route => route.fulfill({body:'Fixture site'}));
    await target.goto(origin + '/cassini-enable');
    await popup.goto('chrome-extension://' + extensionId + '/popup.html');
    const result = await popup.evaluate(async ({url,site}) => {
      const [tab] = await chrome.tabs.query({url});
      return chrome.runtime.sendMessage({target:'background',type:'detectSite',tabId:tab.id,site,enabled:true});
    }, {url:target.url(),site:protocol+'//'+hostname});
    if (result?.error) throw Error(result.error);
  } finally {await popup.close(); await target.close();}
}
